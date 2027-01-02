"""Read-only LCD profile refresh. The only remote operation here is a file read.
The renderer receives no SSH, Hub or live input object.
"""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import queue
import re
import shlex
import shutil
import subprocess
import tarfile
import tempfile
import threading
import time

CONFIG = 'remote_rf_config.json'
SETTINGS = 'remote_settings.conf'
RUNTIME = Path(__file__).resolve().parent / 'offline950'
SIZE = 240 * 320 * 2
MAX_FILE = 24 << 20
MAX_PROFILE = 180 << 20
FILES = re.compile(r'(?:remote_rf_config\.json|remote_settings\.conf|(?:themes|assets)/(?:[\w.-]+/)*[\w.-]+\.(?:png|webp|gif|jpg|jpeg|json|faa|ttf|bin|bmp))\Z')
# The handset knows what it has received, even when a different client made the change.
# BusyBox hashes the inputs in place. No framebuffer, input helper, RF or Hub interface.
INDEX = """cd /data || exit 1
B=/data/busybox
test -s remote_rf_config.json && test -s remote_settings.conf || exit 2
set -- remote_rf_config.json remote_settings.conf
for d in themes assets; do
  if test -d "$d"; then set -- "$@" "$d"; fi
done
"$B" find "$@" -type f -print0 | "$B" xargs -0 "$B" sha256sum || exit 3
"$B" md5sum remote_ui || exit 4"""
FLAGS = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
PREFS = set('original_home_activities home_key_activities physical_nav touch swipe_all_pages touch_sens cap_buttons confirm_act no_screen clean_wake '
            'key_hint prefer_theme_icons layout order screen_buttons_layout font_size numpad_enabled key_ack_enabled language theme theme_day '
            'theme_night theme_auto night_start night_end battery_display '
            'grid_size activity_grid_size menu_font_size home_footer tile_style'.split())


def reason(exc):
    if isinstance(exc, PermissionError) and exc.filename:
        # Keep Windows paths intact and copyable, including both ends of a rename.
        path = str(exc.filename)
        if exc.filename2:
            path += ' -> ' + str(exc.filename2)
        return f"[WinError {exc.winerror}] {exc.strerror}: {path}" if getattr(exc, 'winerror', None) else str(exc)
    if isinstance(exc, FileNotFoundError):
        return 'Missing WSL Ubuntu or simulator files. Previous map kept.'
    if isinstance(exc, (tarfile.TarError, UnicodeError, json.JSONDecodeError)):
        return 'Incomplete 950 data. Retry Remap after syncing.'
    if isinstance(exc,(ValueError,RuntimeError,PermissionError)) and str(exc):
        return str(exc)[:180]
    return 'Could not verify the offline display. Check USB, SSH and WSL Ubuntu. Previous map kept.'


def index(raw):
    entries = {}
    for line in raw.decode('utf8').splitlines():
        digest, space, name = line.partition('  ')
        if not space or len(name) > 210 or not re.fullmatch(r'[0-9a-f]{32}|[0-9a-f]{64}', digest):
            raise ValueError('Incomplete 950 file index')
        if name in entries or '..' in name or name.startswith('/') or '\\' in name:
            raise ValueError('Unexpected 950 asset path')
        if name == 'remote_ui' and len(digest) == 32:
            entries[name] = digest
        elif FILES.fullmatch(name) and len(digest) == 64:
            entries[name] = digest
        elif name in (CONFIG, SETTINGS) or name.endswith('/theme.json'):
            raise ValueError('Missing asset hash')
    if not entries.keys() >= {CONFIG, SETTINGS, 'remote_ui'} or len(entries) > 10000:
        raise ValueError('The 950 returned an incomplete profile')
    return entries


def read_ssh(argv, cmd, limit, cancel):
    if not argv or Path(argv[0]).stem.lower() != 'ssh' or argv[-1] == 'sh':
        raise ValueError('Remap requires a trusted USB SSH connection')
    # All commands are generated below. No endpoint accepts a shell command.
    proc = subprocess.Popen([argv[0], '-o', 'ClearAllForwardings=yes', '-o', 'ForwardAgent=no',
                             '-o', 'StrictHostKeyChecking=yes', *argv[1:], cmd],
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, creationflags=FLAGS)
    blocks = bytearray()

    def receive():
        while chunk := proc.stdout.read(65536):
            blocks.extend(chunk)
            if len(blocks) > limit:
                proc.kill()
                break

    reader = threading.Thread(target=receive, daemon=True)
    reader.start()
    deadline = time.monotonic() + 80
    try:
        while reader.is_alive():
            if cancel.is_set() or time.monotonic() > deadline:
                raise RuntimeError('Read stopped or timed out')
            reader.join(.15)
        if proc.wait(timeout=4) or len(blocks) > limit:
            raise RuntimeError('Read-only access to the 950 failed')
        return blocks
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        reader.join(2)
        proc.stdout.close()


def update_files(remote, entries, cache, cancel, progress):
    wanted = []
    for name,digest in entries.items():
        if name=='remote_ui':
            continue
        path=cache/digest
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest()!=digest:
            wanted.append(name)
    seen = set()
    for i in range(0, len(wanted), 100):
        if cancel.is_set():
            raise RuntimeError('Remap cancelled')
        part = wanted[i:i+100]
        progress(f'Reading changed display files · {i + len(part)} of {len(wanted)}')
        cmd = "cd /data && /data/busybox tar cf - " + ' '.join(map(shlex.quote, part))
        with tarfile.open(fileobj=io.BytesIO(remote(cmd, MAX_PROFILE)), mode='r:') as stream:
            for item in stream:
                name = item.name
                if not item.isfile() or name not in part or name in seen or item.size > MAX_FILE:
                    raise ValueError('Unexpected entry in display files')
                blob = stream.extractfile(item).read()
                if len(blob) != item.size or hashlib.sha256(blob).hexdigest() != entries[name]:
                    raise ValueError('The 950 changed while reading. Retry Remap.')
                dest = cache/entries[name]
                with tempfile.NamedTemporaryFile(dir=cache, delete=False) as f:
                    f.write(blob)
                os.replace(f.name, dest)
                seen.add(name)
    if len(seen) != len(wanted):
        raise ValueError('Incomplete transfer of 950 display files')
    return len(wanted)


def gesture(a):
    kind = a.get('kind')
    if not kind:
        return [0, 0, 0, 0, 0]
    if kind == 'go':
        dest = a.get('dest')
        if dest == 'menu':
            return [3, 364, 1400, 0, 0]
        if dest not in ('activities', 'devices', 'back'):
            raise ValueError('Open Activities or Devices and navigate from there')
        return [3, dict(activities=364, devices=102, back=-1)[dest], 80, 0, 0]
    if kind == 'key':
        code = a['code']
        if type(code) is not int or not -1 <= code <= 767:
            raise ValueError('Invalid simulated key')
        return [3, -1 if code == 174 else code, min(10000,max(20,int(a.get('ms',80)))),0,0]
    if kind == 'idle':
        return [0, 180, 0, 0, 0]
    points = [[a['x'], a['y']]] if kind == 'tap' else a.get('points') if kind == 'path' else None
    if not isinstance(points,list) or not 1 <= len(points) <= 25 or (kind == 'path' and len(points)<2):
        raise ValueError('Invalid simulator path')
    total = 0
    for i,p in enumerate(points):
        if not isinstance(p,list) or len(p) != (3 if i else 2) or any(type(x) is not int for x in p):
            raise ValueError('Invalid simulator coordinates')
        if not (0 <= p[0] < 240 and 0 <= p[1] < 320):
            raise ValueError('Outside LCD')
        if i:
            total += p[2]
            if p[2] < 0 or total > 10000:
                raise ValueError('Invalid path duration')
    if kind == 'tap':
        return [1,*points[0],min(10000,max(20,int(a.get('ms',55)))),0]
    return [4,*points[0],len(points)-1,0,*[v for pt in points[1:] for v in pt]]


class Firmware:
    def __init__(self, archive):
        self.lock = threading.Lock()
        self.proc = None
        self.started = time.monotonic()
        env = os.environ.copy()
        env['NGPC_PROFILE'] = str(Path(archive).resolve())
        cmd = ['/bin/bash','--noprofile','--norc','./start.sh']
        if os.name == 'nt':
            env['WSLENV'] = 'NGPC_PROFILE/p:' + env.get('WSLENV','')
            cmd = ['wsl.exe','-d','Ubuntu','--exec',*cmd]
        self.proc = subprocess.Popen(cmd,
                                     cwd=RUNTIME, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     creationflags=FLAGS)

    def close(self):
        p = self.proc
        if p and p.poll() is None:
            with contextlib.suppress(OSError):
                p.stdin.close()
            try:
                p.wait(timeout=1.5)
            except subprocess.TimeoutExpired:
                p.kill()
        if p:
            p.stdout.close()

    def display(self, action):
        msg = (' '.join(map(str,gesture(action)))+'\n').encode('ascii')
        with self.lock:
            proc = self.proc
            def transfer():
                proc.stdin.write(msg)
                proc.stdin.flush()
                status = proc.stdout.readline(1024)
                if not status.endswith(b'\n'):
                    raise OSError('950 simulator stopped. Check WSL Ubuntu and the local profile.')
                frame = proc.stdout.read(SIZE)
                if len(frame)!=SIZE:
                    raise OSError('Incomplete offline LCD')
                return json.loads(status),frame

            timer = threading.Timer(17, lambda: proc.kill() if proc.poll() is None else None)
            timer.daemon = True
            timer.start()
            try:
                return transfer()
            finally:
                timer.cancel()


class SavedProfile:
    """Single active, last-known-good map. Build a replacement before switching."""
    def __init__(self, root, runner=Firmware):
        self.root = Path(root).resolve()
        self.engine = runner
        self.active = None
        self.lock = threading.RLock()
        self.version = 0
        self.ticking = False
        self.stale = ''
        self.stamp = None
        self.profile = self.root / 'profile.tar'
        try:
            with tarfile.open(self.profile,'r:') as tar:
                self.stamp = json.load(tar.extractfile('.map.json'))
            if not isinstance(self.stamp, dict) or not isinstance(self.stamp.get('files'), dict):
                raise ValueError('Missing local map index')
            if not self.stamp['files'].get('remote_ui') and not self.stamp.get('backup'):
                raise ValueError('Missing local map index')
            self.stamp['archive'] = hashlib.sha256(self.profile.read_bytes()).hexdigest()
        except PermissionError as exc:
            self.stamp = None
            self.stale = reason(exc)
        except (OSError,ValueError,KeyError,tarfile.TarError):
            self.stamp = None

    def summary(self):
        st = self.stamp or {}
        return dict(ready=bool(st),version=self.version,activities=st.get('activities',0),
                    devices=st.get('devices',0),stale=self.stale,theme=st.get('theme',''))

    def forget(self):
        with self.lock:
            self.close()
            self.profile.unlink(missing_ok=True)
            self.stamp = None
            self.stale = ''
            self.version += 1
            for p in (self.root/'icons').glob('*'):
                if re.fullmatch('[a-f0-9]{64}',p.name):
                    p.unlink(missing_ok=True)

    def invalidate(self, message):
        self.stale = message

    def close(self):
        with self.lock:
            if self.active:
                self.active.close()
                self.active = None

    def render(self, action):
        with self.lock:
            if not self.active:
                self.active = self.engine(self.profile)
            try:
                state, pixels = self.active.display(action)
            except Exception:
                self.close()
                raise
            self.ticking = bool(state.get('notice') or state.get('switching') or state.get('scrolling') or state.get('transition') or state.get('confirm',-1)>=0)
            return ('local|sim/'+state['view'], state['view'], pixels)

    def rebuild(self, remote, cancel, progress, hub, theme, publish):
        cache = self.root/'icons'
        cache.mkdir(exist_ok=True, parents=True)
        progress('Checking the 950’s files · read only')
        entries = index(remote(INDEX, 4 << 20))
        stamp = {'files':entries,'hub':hub,'theme':theme,'engine':hashlib.sha256((RUNTIME/'sim950').read_bytes()).hexdigest()}
        current = self.stamp and all(self.stamp.get(k)==v for k,v in stamp.items())
        if current and self.profile.is_file() and self.stamp.get('archive') == hashlib.sha256(self.profile.read_bytes()).hexdigest():
            with self.lock:
                prior = self.stamp
                if not self.active:
                    self.render({})
                if cancel.is_set():
                    raise RuntimeError("Remap stopped")
                publish(prior,None,None)
            return 0
        updated = update_files(remote, entries, cache, cancel, progress)
        progress('Checking the snapshot and rendering locally')
        if index(remote(INDEX, 4 << 20)) != entries:
            raise ValueError('Remote changed during Remap. Retry when syncing finishes.')
        if sum((cache/entries[name]).stat().st_size for name in entries if name!='remote_ui')>MAX_PROFILE:
            raise ValueError('Profile too large')
        try:
            self._build(stamp, lambda name: (cache/entries[name]).read_bytes(), publish, cancel)
        finally:
            (cache/entries[SETTINGS]).unlink(missing_ok=True)
        return updated

    def upgrade_grid(self, root, theme):
        """Replace a partial picture map using only a saved 950 backup."""
        for path in sorted((Path(root) / '950').glob('*.tar.gz'), reverse=True):
            try:
                # Read regular display files in one pass. No archive paths are extracted.
                with tarfile.open(path, 'r|gz') as archive:
                    files = {}
                    total = 0
                    for item in archive:
                        name = item.name.removeprefix('./')
                        if not item.isfile() or not FILES.fullmatch(name):
                            continue
                        total += item.size
                        if ('..' in name or name in files or item.size > MAX_FILE
                                or total > MAX_PROFILE or len(files) >= 10000):
                            raise ValueError('Invalid backup display files')
                        files[name] = archive.extractfile(item).read()
                if not files.keys() >= {CONFIG, SETTINGS}:
                    continue
                entries = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
                stamp = dict(files=entries, backup=True, theme=theme, hub=None)
                self.root.mkdir(parents=True, exist_ok=True)
                self._build(stamp, files.__getitem__, self.commit)
                return True
            except (tarfile.TarError, EOFError, ValueError, KeyError, UnicodeError):
                continue
        return False

    def _build(self, stamp, read, publish, cancel=None):
        entries = stamp['files']
        theme = stamp['theme']
        config = json.loads(read(CONFIG))
        if not isinstance(config,dict) or not config.get('activities') and not config.get('devices'):
            raise ValueError('Incomplete 950 configuration')
        if not isinstance(config.get('devices',[]),list) or not isinstance(config.get('activities',[]),list):
            raise ValueError('Invalid activity or device list')
        preferences = read(SETTINGS)
        stamp['settings'] = hashlib.md5(preferences, usedforsecurity=False).hexdigest()
        options = dict(line.split('=', 1) for line in preferences.decode('utf8','replace').splitlines() if '=' in line)
        if options.get('theme_auto') != '1':
            theme = options.get('theme', theme).strip()
            stamp['theme'] = theme
        stamp.update(activities=len(config.get('activities',[])),devices=len(config.get('devices',[])))
        # Windows keeps the source ACL on rename. Stage beside profile.tar so
        # the archive inherits the cache directory's permissions from creation.
        with tempfile.NamedTemporaryFile(dir=self.root, prefix='remap-', suffix='.tar', delete=False) as tmp:
            path = Path(tmp.name)
        try:
            def add(archive,name,data):
                item=tarfile.TarInfo(name)
                item.size=len(data)
                archive.addfile(item,io.BytesIO(data))
            with tarfile.open(path,'w') as archive:
                add(archive,'.map.json',json.dumps(stamp).encode())
                for name,digest in entries.items():
                    if name=='remote_ui':
                        continue
                    raw = preferences if name == SETTINGS else read(name)
                    if hashlib.sha256(raw).hexdigest()!=digest:
                        raise ValueError('Display cache failed validation')
                    if name==SETTINGS:
                        # Only display preferences enter the simulator.
                        raw=b'\n'.join(s for s in raw.splitlines() if s.partition(b'=')[0].decode('ascii','ignore') in PREFS)+b'\n'
                        if not raw.strip():
                            raise ValueError('Empty settings')
                    if name==SETTINGS and theme and theme!='theme' and re.fullmatch(r'[A-Za-z0-9_.-]+',theme):
                        raw+=('theme='+theme+'\n'+'theme_auto=0\n').encode()
                    add(archive,'data/'+name,raw)
            if cancel is not None and cancel.is_set():
                raise RuntimeError('Cancelled')
            worker=self.engine(path)
            try:
                state,pixels=worker.display({})
                if len(pixels)!=SIZE or not any(pixels) or state['activityCount']!=stamp['activities'] or state['devices']!=stamp['devices']:
                    raise ValueError('The offline firmware could not load every activity and device')
                if theme and theme!='theme' and theme!=state['theme']:
                    raise ValueError('The requested theme is missing or unsupported by the offline firmware')
                stamp['archive'] = hashlib.sha256(path.read_bytes()).hexdigest()
                with self.lock:
                    publish(stamp,path,worker)
                    worker = None
            finally:
                if worker:
                    worker.close()

        finally:
            path.unlink(missing_ok=True)

    def commit(self,stamp,create,worker):
        if create:
            os.replace(create,self.profile)
            self.close()
            self.active=worker
            for old in (self.root/'icons').glob('*') if not stamp.get('backup') else ():
                if re.fullmatch('[a-f0-9]{64}',old.name) and (old.name == stamp['files'][SETTINGS] or old.name not in stamp['files'].values()):
                    with contextlib.suppress(OSError):
                        old.unlink()
        self.stamp=stamp
        self.stale=''
        self.version+=1
