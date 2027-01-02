"""Run in the isolated ng-pc tree with python -B test_ng-pc.py."""
import io
import base64
import http.client
import json
import logging
import sys
import tarfile
import tempfile
import threading
import time
import unittest
import zlib
from contextlib import closing
from pathlib import Path

import offline_map
from unittest.mock import Mock, patch
import pc_control as pc
import screen_map as sm

class SwipeIntegration(unittest.TestCase):
    def test_swipe_sequence_is_observable_without_a_window(self):
        with tempfile.TemporaryDirectory() as scratch, closing(sm.ScreenMap(":memory:")) as mapping:
            directory = Path(scratch)
            events_path = directory / "events.jsonl"
            journal = logging.Logger("swipe test", logging.INFO)
            writer = logging.FileHandler(events_path, encoding="utf-8")
            journal.addHandler(writer)
            self.addCleanup(writer.close)
            simulator = (f"import os,runpy; os.environ['PCC_SIM_STATE']={str(directory / 'state.json')!r};"
                         f"runpy.run_path({str(pc.HERE / 'sim950.py')!r},run_name='__main__')")
            bridge = pc.Controller(lambda: [sys.executable, "-B", "-c", simulator], pc.Bus(journal), mapping)
            bridge.input_on = True
            bridge.connect()
            self.assertEqual(bridge.status, "online")
            bridge.check_screen()
            handler = type("SwipeHandler", (pc.Handler,), {"ctl": bridge, "token": "swipe-test"})
            with pc.Server(("127.0.0.1", 0), handler) as server:
                handler.port = server.server_port
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
                try:
                    bridge.perform({"kind": "go", "dest": "numpad"})
                    bridge.check_screen()
                    for index, (direction, view) in enumerate([
                        ("right", "activity_commands"), ("right", "favorites"),
                        ("left", "activity_commands"), ("right", "favorites"), ("right", "activities"),
                    ], 1):
                        start, end = (40, 210) if direction == "right" else (210, 40)
                        source = bridge.lcd["page"]
                        source_seq = bridge.lcd["seq"]
                        action = {"kind": "path", "points": [[start, 160], [end, 160, 45]],
                                  "preview_id": f"test-{index}"}
                        conn.request("POST", "/api/act", json.dumps(action),
                                     {"X-PCC-Token": handler.token, "Content-Type": "application/json"})
                        response = conn.getresponse()
                        self.assertEqual(response.status, 202)
                        response.read()
                        bridge.perform(bridge.actions.get(timeout=1))
                        deadline = time.monotonic() + 4
                        while bridge.lcd["through"] < bridge.gesture_no and time.monotonic() < deadline:
                            bridge.check_screen()
                            time.sleep(.015)
                        self.assertEqual(bridge.lcd["through"], bridge.gesture_no)
                        self.assertEqual(sm.view_of(bridge.lcd["page"]), view)
                        self.assertGreater(bridge.lcd["seq"], source_seq)
                        conn.request("GET", "/frame?t=swipe-test")
                        response = conn.getresponse()
                        self.assertEqual(int(response.getheader("X-Frame-Through")), bridge.gesture_no)
                        self.assertEqual(len(response.read()), pc.FRAME_BYTES)
                        note = {"n": bridge.gesture_no, "preview_id": action["preview_id"], "source": source,
                                "actual": bridge.lcd["page"], "direction": direction}
                        conn.request("POST", "/api/note", json.dumps({"text": "LCD test", "lcd_timing": note}),
                                     {"X-PCC-Token": handler.token, "Content-Type": "application/json"})
                        response = conn.getresponse()
                        self.assertEqual(response.status, 200)
                        response.read()
                    conn.request("GET", "/api/map/swipes?t=swipe-test")
                    response = conn.getresponse()
                    self.assertEqual(response.status, 200)
                    catalog = json.loads(response.read())
                    self.assertEqual(len(catalog["edges"]), 4)
                    self.assertEqual(set(catalog["frames"]), {edge[2] for edge in catalog["edges"]})
                    self.assertTrue(all(len(zlib.decompress(base64.b64decode(blob))) == pc.FRAME_BYTES
                                        for blob in catalog["frames"].values()))
                finally:
                    conn.close()
                    server.shutdown()
                    processes = [channel.proc for channel in (bridge.inp, bridge.scr) if channel and channel.proc]
                    bridge.drop("test complete")
                    for process in processes:
                        process.wait(timeout=5)
                        for stream in (process.stdin, process.stdout, process.stderr):
                            stream.close()
                    writer.close()
            events = [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines()]
            samples = [row for row in events if row["event"] == "lcd_timing"]
            self.assertEqual([sm.view_of(row["actual"]) for row in samples],
                             ["activity_commands", "favorites", "activity_commands", "favorites", "activities"])
            for sample in samples:
                self.assertTrue(any(row["event"] == "receipt" and row.get("preview_id") == sample["preview_id"]
                                    and row["n"] == sample["n"] for row in events))
                self.assertTrue(any(row["event"] == "bridge_timing" and row["n"] == sample["n"] for row in events))


class LCD(unittest.TestCase):
    def setUp(self):
        self.m=sm.ScreenMap(':memory:')
        self.addCleanup(self.m.close)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        settings = patch.object(pc, "SETTINGS_FILE", Path(tmp.name) / "settings.json")
        settings.start()
        self.addCleanup(settings.stop)
        self.c=c=pc.Controller(lambda: self.fail('unexpected channel'),pc.Bus(),self.m)
        c.log=Mock()
        c.theme='test'
        c.connected=True
        c.status='online'
        c.state=dict(view='devices',list_offset=0,screen_on=True,settled=True,busy=False,touch_enabled=True,menu=False,selected_device=2)
        c.state_at=pc.time.monotonic()
        c.ui_call=Mock(side_effect=AssertionError('unexpected helper call'))
        c.settings['backup_root'] = tmp.name
        self.key=c.pkey(c.state)
        self.frame=bytes(sm.FRAME_BYTES)
        self.wheel=dict(kind='path',points=[[120,210],[120,102,100],[120,102,75]])
        self.m.learn_page(self.key,'Devices',self.frame)

    def test_save_cached_screenshot_in_safe_mode_without_a_live_frame(self):
        ctl = self.c
        ctl.set_input(False)
        ctl.connected = False
        ctl.settings.update(shots_dir=ctl.settings["backup_root"], shot_scale="2")
        handler = type("ScreenshotHandler", (pc.Handler,), {"ctl": ctl, "token": "test"})
        with pc.Server(("127.0.0.1", 0), handler) as server:
            handler.port = server.server_port
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
                try:
                    headers = {"X-PCC-Token": "test", "Content-Type": "application/octet-stream"}
                    pixels = b"\x00\xf8" * (pc.W * pc.H)
                    conn.request("POST", "/api/shot", pixels[:-1], headers)
                    reply = conn.getresponse()
                    self.assertEqual(reply.status, 400)
                    reply.read()

                    conn.request("POST", "/api/shot", pixels, headers)
                    reply = conn.getresponse()
                    self.assertEqual(reply.status, 200)
                    saved = Path(json.loads(reply.read())["path"])
                    self.assertTrue(saved.name.startswith("950-cached-"))
                    self.assertEqual(saved.read_bytes(), pc.rgb565_to_png(pixels, 2))
                finally:
                    conn.close()
            finally:
                server.shutdown()
                worker.join()
        self.assertFalse(ctl.input_on)
        ctl.ui_call.assert_not_called()

    def test_connect_with_backup_without_firmware_hash(self):
        c = self.c
        c.profile = offline_map.SavedProfile(c.settings["backup_root"])
        c.profile.stamp = dict(files={}, backup=True, theme=c.theme)
        info = dict(theme=c.theme, ui_md5="current")
        c.update_remote_info(info)
        self.assertFalse(c.profile.stale)
        c.profile.stamp["files"]["remote_ui"] = "previous"
        c.update_remote_info(info)
        self.assertTrue(c.profile.stale)
        c.ui_call.assert_not_called()

    def test_backup_checks_only_saved_files(self):
        c = self.c
        c.profile = offline_map.SavedProfile(c.settings["backup_root"])
        c.profile.stamp = dict(files={offline_map.CONFIG: "a"*64, offline_map.SETTINGS: "b"*64},
                               backup=True, hub=None)
        c.set_hub_digest("first")
        self.assertFalse(c.profile.stale)
        c.readonly_source = Mock(side_effect=OSError("offline"))
        c.probe_profile()
        self.assertFalse(c.map_status()["reasons"])
        def index(config):
            return (f"{config*64}  {offline_map.CONFIG}\n{'b'*64}  {offline_map.SETTINGS}\n"
                    f"{'c'*32}  remote_ui\n{'d'*64}  assets/extra.png\n").encode()
        c.readonly_source = lambda: Mock(side_effect=[index("a")])
        c.probe_profile()
        self.assertFalse(c.profile.stale)
        c.readonly_source = lambda: Mock(return_value=index("e"))
        c.probe_profile()
        self.assertIn("changed", c.profile.stale)
        c.readonly_source = lambda: Mock(return_value=index("a"))
        c.probe_profile()
        self.assertFalse(c.profile.stale)

    def test_denied_profile_reports_the_original_file(self):
        root = Path(self.c.settings["backup_root"]).resolve() / "profile"
        path = root / "profile.tar"
        with patch.object(tarfile, "open", side_effect=PermissionError(13, "Access is denied", str(path), 5)):
            saved = offline_map.SavedProfile(root)
        self.assertEqual(saved.profile, path)
        self.assertIn(str(path), saved.stale)
        self.assertFalse(saved.stamp)

    def test_clean_install_opens_local_backup(self):
        c = self.c
        c.set_input(False)
        c.connected = False
        c.readonly_source = Mock(side_effect=AssertionError("unexpected remote read"))
        root = Path(c.settings["backup_root"])
        cache = root / "profile"
        c.profile = offline_map.SavedProfile(cache, runner=Mock())
        engine = c.profile.engine.return_value
        self.addCleanup(c.profile.close)
        self.m.forget()
        self.assertEqual(self.m.counts()["pages"], 0)
        (root / "950").mkdir()
        with tarfile.open(root / "950" / "saved.tar.gz", "w:gz") as archive:
            for name, content in [(offline_map.CONFIG, b'{"activities":[{}],"devices":[]}'),
                                  (offline_map.SETTINGS, b'theme=test\nprivate=ignore\n'),
                                  ('unrelated.txt', b'ignore')]:
                item = tarfile.TarInfo("./" + name)
                item.size = len(content)
                archive.addfile(item, io.BytesIO(content))
        state = dict(view="activities", activityCount=1, devices=0, theme="test")
        engine.display.return_value = state, bytes([1]) * offline_map.SIZE
        self.assertEqual(c.browse("", {})[0], "local|sim/activities")
        with tarfile.open(c.profile.profile) as profile:
            self.assertNotIn("data/unrelated.txt", profile.getnames())
            self.assertNotIn(b"private", profile.extractfile("data/" + offline_map.SETTINGS).read())
        saved = offline_map.SavedProfile(c.profile.root)
        self.assertTrue(saved.summary()["ready"])
        self.assertFalse(saved.stale)
        c.browse("", {})
        c.profile.engine.assert_called_once()
        staged = c.profile.engine.call_args.args[0]
        self.assertEqual(staged.parent, c.profile.profile.parent)
        self.assertFalse(staged.exists())
        c.profile.forget()
        self.m.forget()
        self.assertIsNone(c.browse("", {}))
        self.assertFalse(c.snapshot()["map"]["offline"]["ready"])
        c.readonly_source.assert_not_called()
        c.ui_call.assert_not_called()
        self.assertTrue(c.actions.empty())

    def test_grid_pages_and_local_swipes(self):
        c = self.c
        c.state.update(view="activities", selected_activity=9, list_offset=477)
        start = c.pkey(c.state)
        self.m.learn_move(self.key, "go:activities:0", start)
        self.m.learn_page(start, "Activities", self.frame)
        self.m.learn_page("test|activities/grid0/list0", "Home", self.frame)
        self.m.learn_page("test|activities/grid2/list0", "End", self.frame)
        c.set_input(False)
        home = "test|activities/grid0/list0"
        second = c.browse(home, self.wheel)[0]
        self.assertEqual(second, start)
        third = c.browse(second, self.wheel)[0]
        self.assertIsNone(c.browse(third, self.wheel))
        self.assertEqual(c.browse(third, dict(kind="path", points=[[120, 90], [120, 230, 100]]))[0], second)
        cmd = "test|activity_commands/act9/list0"
        self.m.learn_page(cmd, "Commands", self.frame)
        self.assertEqual(c.browse(second, dict(kind="tap", x=165, y=148))[0], cmd)
        c.ui_call.assert_not_called()

    def test_safe_swipe_uses_running_hub_activity_instead_of_home_selection(self):
        c = self.c
        c.set_input(False)
        c.state.update(view="activities", selected_activity=0)
        src = c.pkey(c.state)
        c.lcd = dict(page=src, content="body", seq=4)
        c.activity_commands = {"tv": ("Watch TV", ["Guide"]), "music": ("Music", ["Play"])}
        c.settings["hub_address"] = "http://hub"
        swipe = dict(kind="path", points=[[200, 160], [40, 160, 60]])
        stale = src.replace("grid0", "grid1")
        with self.assertRaisesRegex(ValueError, "screen changed"):
            c.browse(stale, swipe, "body")
        for activity, name in [("music", "Music"), ("tv", "Watch TV")]:
            c.hub_activity = ("http://hub", pc.time.monotonic(), activity)
            _, label, picture = c.browse(src, swipe, "body")
            self.assertEqual(label, name)
            self.assertEqual(picture["name"], name)
        c.hub_activity = ("http://hub", pc.time.monotonic() - 7, "tv")
        self.assertIsNone(c.activity_context())
        c.ui_call.assert_not_called()
        self.assertTrue(c.actions.empty())

    def test_saved_grid_uses_tiles_and_ignores_focus_changes(self):
        c = self.c
        c.set_input(False)
        home = "test|activities/list0"
        other = "test|activities/list162"
        for key in (home, other):
            self.m.learn_page(key, "Activities", self.frame)
        for i in (0, 1, 3, 9):
            dst = f"test|activity_commands/act{i}/list0"
            self.m.learn_page(dst, "Commands", self.frame)
        self.m.learn_move(home, "tap:10:4", "test|activity_commands/act1/list0")
        for x, y, i in [(8, 39, 0), (224, 108, 1), (179, 163, 3)]:
            hit = c.browse(other, dict(kind="tap", x=x, y=y))
            self.assertEqual(hit[0], f"test|activity_commands/act{i}/list0")
            self.assertEqual(c.browse(hit[0], dict(kind="key", code=364))[0], home)
        for x, y in [(119, 60), (32, 25), (68, 183)]:
            self.assertIsNone(c.browse(home, dict(kind="tap", x=x, y=y)))
        self.assertIsNone(c.browse(home, self.wheel))
        self.assertTrue(c.actions.empty())
        c.ui_call.assert_not_called()

    def test_local_commands(self):
        c = self.c
        c.set_input(False)
        c.command_preview = [(f"Activity {i}", [str(j) for j in range(21)]) for i in range(12)]
        for i in range(12):
            home = f"test|activities/grid{i // 6}/list0"
            self.m.learn_page(home, "Activities", self.frame)
            tap = dict(kind="tap", x=60 + 116 * (i % 2), y=75 + 90 * ((i % 6) // 2))
            key, name, page = c.browse(home, tap)
            self.assertEqual(name, f"Activity {i}")
            self.assertEqual(page["labels"][0], "0")
            key, _, page = c.browse(key, self.wheel)
            self.assertEqual(page["offset"], 106)
            self.assertEqual(page["labels"], c.command_preview[i][1])
            self.assertEqual(c.browse(key, dict(kind="tap", x=65, y=287))[0], key)
            for _ in range(12):
                key, _, page = c.browse(key, self.wheel)
            self.assertEqual(page["offset"], 21 * 53 - 6 - 268)
            self.assertEqual(c.browse(key, dict(kind="tap", x=65, y=313))[0], home)
        self.assertTrue(c.actions.empty())
        c.ui_call.assert_not_called()

    def test_saved(self):
        c=self.c
        c.set_input(False)
        self.assertEqual(c.browse('',{})[0],self.key)
        for n in [0,7,2,11]:
            self.m.learn_page(self.key[:-1]+str(n*50),'Devices',self.frame)
        self.m.learn_page(self.key.replace('dev2','dev3')[:-1]+'20','Other device',self.frame)
        self.m.learn_page(self.key.replace('test|','other|')[:-1]+'10','Other theme',self.frame)
        k=c.browse(self.key,self.wheel)[0]
        self.assertEqual(k,self.key[:-1]+'100')
        self.assertEqual(c.browse(k,self.wheel)[0],self.key[:-1]+'350')
        self.assertEqual(c.browse(k,dict(kind='path',points=[[120,92],[120,200,100]]))[0],self.key)
        self.assertIsNone(c.browse(self.key,dict(kind='wake')))
        self.assertIsNone(c.browse(self.key,dict(kind='tap',x=33,y=39)))
        self.assertIsNone(c.browse(self.key.replace('test|','other|'),{}))
        self.assertIsNone(c.browse(self.key,dict(kind='key',code=115,ms=60)))
        self.assertTrue(c.actions.empty())
        c.ui_call.assert_not_called()
        c.set_input(True)
        with self.assertRaises(PermissionError): c.browse(k,{})

    def test_learned(self):
        c=self.c
        c.set_input(False)
        other='test|settings/display/list0'
        self.m.learn_page(other,'Display',self.frame)
        for a in [dict(kind='key',code=102),dict(kind='go',dest='display'),dict(kind='tap',x=20,y=40),
                  dict(kind='tap',x=20,y=40,ms=700),dict(kind='path',points=[[200,200],[40,200,90]])]:
            self.m.learn_move(self.key,sm.action_sig(a),other)
            self.assertEqual(c.browse(self.key,a)[0],other)
        self.assertEqual(c.browse(other,dict(kind='go',dest='display'))[0],other)
        self.assertFalse(c.input_on)
        self.assertTrue(c.actions.empty())
        c.ui_call.assert_not_called()

    def test_mode_memory_and_empty_cache(self):
        c = self.c
        self.m.forget()
        self.assertFalse(c.input_on)
        self.assertIsNone(c.browse("", {}))
        empty = c.snapshot()
        self.assertFalse(empty["input_on"])
        self.assertEqual(empty["map"]["pages"], 0)
        self.assertIsNone(empty["map"]["offline"])
        self.assertFalse(c.keep_awake)
        with self.assertRaises(PermissionError):
            c.submit(self.wheel)
        for active in (True, False):
            c.set_input(active)
            restarted = pc.Controller(lambda: self.fail("unexpected channel"), pc.Bus(), self.m)
            self.assertIs(restarted.input_on, active)
        pc.SETTINGS_FILE.write_text('{"input_on":"false"}')
        self.assertFalse(pc.Controller(None, pc.Bus()).input_on)

    def test_active_dispatch(self):
        c = self.c
        c.set_input(True)
        c.ui_call.side_effect = None
        c.ui_call.return_value = ([], 1, 1)
        c.start_prediction = Mock()
        for code in (pc.KEYS["power"], pc.KEYS["volup"], pc.KEYS["up"]):
            c.perform(dict(kind="key", code=code))
            self.assertEqual(c.ui_call.call_args.args[0], f"pcc_do --rf key {code} 60")
        c.state_at = pc.time.monotonic()
        c.perform(self.wheel)
        self.assertTrue(c.ui_call.call_args.args[0].startswith("pcc_do path "))

    def test_auto_swipe_wakes_and_sends_the_same_first_swipe(self):
        c = self.c
        c.set_input(True)
        c.state = dict(c.state, screen_on=False)
        c.start_prediction = Mock()
        awake = dict(ok=True, screen_on=True, view="activities", settled=True)
        path_reply = dict(awake, status="verified")
        c.ui_call.side_effect = [
            (["ui_inject: " + json.dumps(awake)], 0, 10),
            ([json.dumps(path_reply)], 0, 20),
        ]
        c.perform(dict(self.wheel, auto_run="wake-test"))
        self.assertEqual([call.args[0] for call in c.ui_call.call_args_list],
                         ["pcc_run 'sleep 0'", "pcc_do " + pc.canonical(self.wheel)[0]])
        self.assertEqual(c.gesture_no, 1)

    def test_manual_taps_and_swipes_do_not_dispatch_when_the_handset_is_asleep(self):
        c = self.c
        c.set_input(True)
        c.state = dict(c.state, screen_on=False)
        c.ui_call.side_effect = None
        c.ui_call.return_value = (['{"ok":true,"screen_on":true,"view":"activities"}'], 0, 10)
        for action in (dict(kind="tap", x=60, y=160), self.wheel):
            c.ui_call.reset_mock()
            c.perform(action)
            c.ui_call.assert_called_once()
            self.assertEqual(c.ui_call.call_args.args[0], "pcc_run 'sleep 0'")

    def test_auto_swipe_does_not_send_input_on_the_gesture_screen_after_wake(self):
        c = self.c
        c.set_input(True)
        c.state = dict(c.state, screen_on=False)
        awake = dict(ok=True, screen_on=True, view="gestures", settled=True)
        c.ui_call.side_effect = None
        c.ui_call.return_value = ([json.dumps(awake)], 0, 10)
        c.perform(dict(self.wheel, auto_run="wake-test"))
        c.ui_call.assert_called_once()
        self.assertEqual(c.ui_call.call_args.args[0], "pcc_run 'sleep 0'")

    def test_input_fence(self):
        c=self.c
        c.set_input(True)
        previous = c.input_epoch
        c.submit(self.wheel)
        c.submit(dict(kind="key", code=116))
        with self.assertRaises(PermissionError): c.submit(dict(kind='map'))
        c.set_input(False)
        for a in [dict(kind='map'),dict(kind='wake'),dict(kind='go',dest='devices'),self.wheel]:
            with self.assertRaises(PermissionError): c.submit(a)
            c.perform(a)
        self.assertFalse(c.input_on)
        self.assertTrue(c.actions.empty())
        c.set_input(True)
        with self.assertRaises(PermissionError):
            c.submit(dict(self.wheel, _epoch=previous))
        c.actions.put(None)
        c.input_loop()
        c.ui_call.assert_not_called()

    def test_last_write_fence(self):
        c = self.c
        del c.ui_call
        c.inp = Mock()
        c.inp.lock = pc.threading.Lock()
        c.set_input(True)
        epoch = c.input_epoch
        c.set_input(False)
        c.set_input(True)
        with self.assertRaises(PermissionError):
            c.ui_call("simulator", 1, {"_epoch": epoch})
        c.inp.send.assert_not_called()

    def test_worker(self):
        c=self.c
        c.state_at=0
        c.set_input(True)
        def switch():
            c.set_input(False)
            return None
        c.fresh_state=switch
        c.perform(self.wheel)
        c.ui_call.assert_not_called()

    def test_remap_preserves_mode_and_fences_input_on_every_exit(self):
        c = self.c
        del c.ui_call
        c.inp = Mock()
        c.inp.lock = threading.Lock()
        for active in (True, False):
            c.set_input(active)
            c.keep_awake = active
            for result in ("success", "failure", "cancelled"):
                with self.subTest(active=active, result=result):
                    c.profile = Mock(stamp=None, stale=None)
                    c.profile.summary.return_value = {}
                    entered, finish = threading.Event(), threading.Event()

                    def source():
                        entered.set()
                        finish.wait(3)
                        return Mock()

                    c.readonly_source = source

                    def rebuild(remote, cancel, progress, hub, theme, publish):
                        if result == "failure":
                            raise RuntimeError("Offline test")
                        publish({}, None, None)
                        return 0

                    c.profile.rebuild.side_effect = rebuild
                    before = c.input_epoch
                    stale = dict(self.wheel, _epoch=before)
                    if active:
                        c.submit(self.wheel)
                        stale = c.actions.get_nowait()
                        c.submit(dict(kind="key", code=116))
                    events = c.bus.subscribe()
                    c.remap()
                    try:
                        self.assertTrue(entered.wait(3))
                        self.assertTrue(c.map_running)
                        self.assertEqual(c.input_on, active)
                        self.assertEqual(c.keep_awake, active)
                        self.assertEqual(pc.Controller(None, pc.Bus()).input_on, active)
                        self.assertTrue(c.actions.empty())
                        during = c.input_epoch
                        for action in (self.wheel, {"kind": "wake"}, {"kind": "key", "code": 116}):
                            with self.assertRaises(PermissionError):
                                c.submit(action)
                        with self.assertRaises(PermissionError):
                            c.ui_call("stale", 1, stale)
                        with self.assertRaises(PermissionError):
                            c.set_input(not active)
                        with self.assertRaises(PermissionError):
                            c.browse(self.key, {})
                        if result == "cancelled":
                            c.map_stop.set()
                    finally:
                        finish.set()
                        self.assertTrue(c.remap_gate.acquire(timeout=3))
                        c.remap_gate.release()
                        c.bus.unsubscribe(events)
                    self.assertFalse(c.map_running)
                    map_updates = [json.loads(event.splitlines()[1][6:])
                                   for event in list(events.queue) if event.startswith(b"event: map\n")]
                    self.assertEqual([(m["running"], m["input_epoch"]) for m in map_updates],
                                     [(True, during), (False, c.input_epoch)])
                    self.assertEqual(c.input_on, active)
                    self.assertEqual(pc.Controller(None, pc.Bus()).input_on, active)
                    self.assertEqual(c.profile.commit.call_count, int(result == "success"))
                    self.assertGreater(c.input_epoch, during)
                    for old in (stale, dict(self.wheel, _epoch=during)):
                        with self.assertRaises(PermissionError):
                            c.ui_call("stale", 1, old)
                    c.inp.send.assert_not_called()
                    if active:
                        c.submit(self.wheel)
                        self.assertTrue(c.accepts_input(c.actions.get_nowait()))
                    else:
                        self.assertIsNotNone(c.browse(self.key, {}))

    def test_status(self):
        self.m.learn_move(self.key,'go:devices:0',self.key)
        self.assertTrue(self.c.map_status()['pages_list'][0]['route'])

if __name__=='__main__': unittest.main()
