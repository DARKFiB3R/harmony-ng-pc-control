"""Local backups of the Harmony-NG Hub's settings and the 950's files.

Hub: the settings bundle from `GET /export/bundle` (passwords and keys left out, as the Hub does
without `?secrets=1`), saved as JSON. Needs the Hub's address and an admin access token
(`pat_...`, created in the Hub's web app). The token is stored encrypted with Windows' data
protection for this user (DPAPI), never in settings.json and never sent back to the window.

950: a tar of /data read over SSH (`busybox tar`), in one of three sizes. Nothing is written to
the remote.

Automatic backups are kept to a number (10 for the Hub, 5 for the 950); backups you make with
a button are never removed for you. Nothing here decides when to run; pc_control.py does.
"""

import base64
import ctypes
import ctypes.wintypes
import datetime as dt
import gzip
import hashlib
import http.client
import json
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_ROOT = Path.home() / "Documents" / "Harmony-NG backups"   # the Backups tab can change it
KEEP_AUTO = {"hub": 10, "950": 5}
SCHEDULES = {"hub": ("daily", "weekly", "off"), "950": ("weekly+changes", "weekly", "off")}
PERIOD = {"daily": 86400, "weekly": 7 * 86400, "weekly+changes": 7 * 86400}

# What each 950 backup size takes from /data.
REMOTE_SETS = {
    "settings": "remote_settings.conf remote_settings.conf.handset remote_rf_config.json remote_activity_usage.conf "
                "rcS.local init.sh remote_watchdog.sh safe_reboot.sh themes assets resources luaworks luadraws loggly sync",
    "most": ".",      # with the old remote_ui copies left out (see REMOTE_EXCLUDE)
    "all": ".",
}
REMOTE_EXCLUDE = ["./remote_ui.bak*", "./remote_ui.pre-*", "./.remote-ui*"]
REMOTE_LABEL = {"settings": "Settings and themes", "most": "All but old remote_ui copies", "all": "Everything"}


# ------------------------------------------------------------------ the token, encrypted for this Windows user

class _Blob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _dpapi(data, protect):
    crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
    src = _Blob(len(data), ctypes.cast(ctypes.create_string_buffer(data, len(data)), ctypes.POINTER(ctypes.c_char)))
    out = _Blob()
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    if not fn(ctypes.byref(src), None, None, None, None, 0x1, ctypes.byref(out)):   # 0x1: no UI
        raise OSError("Windows data protection refused")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(out.pbData)


def save_token(path, token):
    Path(path).write_bytes(_dpapi(token.encode("utf-8"), True))


def load_token(path):
    try:
        return _dpapi(Path(path).read_bytes(), False).decode("utf-8")
    except (OSError, ValueError):
        return None


# ------------------------------------------------------------------ pure rules (tested)

def stamp(now=None):
    return (now or dt.datetime.now()).strftime("%Y-%m-%d_%H%M%S")


def safe_name(name):
    """A backup name fit for a file name: letters, digits, spaces, dashes; at most 40 characters."""
    name = re.sub(r"[^A-Za-z0-9 _-]+", "", (name or "").strip())[:40].strip()
    return name


def bundle_digest(bundle):
    """A hash of the Hub's settings that ignores the export's own timestamp, so an unchanged Hub matches."""
    body = {k: v for k, v in bundle.items() if k not in ("timestamp",)}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def changed_sections(old, new):
    """The bundle's sections whose content differs, in a stable order."""
    if not old:
        return []
    keys = sorted(set(old) | set(new))
    return [k for k in keys if k not in ("timestamp", "version") and old.get(k) != new.get(k)]


def to_prune(entries, keep):
    """The automatic backups beyond the newest `keep`; manual ones never."""
    autos = sorted((e for e in entries if e.get("kind") == "auto"), key=lambda e: e["when"], reverse=True)
    return autos[keep:]


def due(schedule, last_auto_when, now=None):
    """True when an automatic backup should be tried."""
    if schedule not in PERIOD:
        return False
    now = now or time.time()
    return last_auto_when is None or now - last_auto_when >= PERIOD[schedule]


# ------------------------------------------------------------------ the store on disk

class Store:
    """One folder per source (hub/, 950/); each backup is a data file plus a .json note beside it."""

    def __init__(self, root):
        self.root = Path(root)

    def folder(self, source):
        p = self.root / source
        p.mkdir(parents=True, exist_ok=True)
        return p

    def list(self, source):
        out = []
        p = self.root / source
        if not p.exists():
            return out
        for meta in p.glob("*.meta.json"):
            try:
                m = json.loads(meta.read_text("utf-8"))
            except (OSError, ValueError):
                continue
            m["id"] = meta.name[:-len(".meta.json")]
            data = p / m.get("file", "")
            m["exists"] = data.exists()
            out.append(m)
        return sorted(out, key=lambda m: m["when"], reverse=True)

    def add(self, source, kind, name, data_name, meta):
        meta = dict(meta, kind=kind, name=name, file=data_name, when=meta.get("when", time.time()))
        base = data_name.split(".")[0]
        (self.folder(source) / f"{base}.meta.json").write_text(json.dumps(meta, indent=1, ensure_ascii=False), "utf-8")
        return meta

    def delete(self, source, backup_id):
        if not re.fullmatch(r"[A-Za-z0-9 _.-]+", backup_id or ""):
            raise ValueError("bad backup id")
        p = self.root / source
        meta = p / f"{backup_id}.meta.json"
        m = json.loads(meta.read_text("utf-8"))
        data = p / m.get("file", "")
        if data.exists() and data.parent == p:
            data.unlink()
        meta.unlink()

    def prune(self, source):
        removed = []
        for m in to_prune(self.list(source), KEEP_AUTO[source]):
            self.delete(source, m["id"])
            removed.append(m["id"])
        return removed


# ------------------------------------------------------------------ the Hub

class HubError(RuntimeError):
    pass


def ir_status(reply):
    """Report IR on or off only when both the Hub and every paired screen remote agree."""
    hub, remotes = reply.get("ir_hub_enabled"), reply.get("ir_remotes")
    if type(hub) is not bool or not isinstance(remotes, list) or not remotes:
        return None, "IR requires compatible firmware on the Hub and a paired remote."
    if any(not isinstance(r, dict) or type(r.get("enabled")) is not bool for r in remotes):
        return None, "IR is unconfirmed. Wake the remote and check the firmware on each paired remote."
    if any(r["enabled"] != hub for r in remotes):
        return None, "The remote and Hub disagree about IR. Check both before using your devices."
    if reply.get("ok") is not True or reply.get("ir_enabled") is not hub:
        return None, "The Hub could not confirm the combined IR setting."
    return hub, ""


class _NoHubRedirect(urllib.request.HTTPRedirectHandler):
    """Keep the saved access token on the Hub the user chose."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def hub_activity(address, token):
    req = urllib.request.Request(address.rstrip("/") + "/api/activity",
                                 headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
    with urllib.request.build_opener(_NoHubRedirect).open(req, timeout=2) as response:
        reply = json.loads(response.read(65536))
    if not isinstance(reply, dict) or reply.get("busy") or reply.get("target"):
        return None
    activity = reply.get("activity")
    return activity if isinstance(activity, str) else None


def hub_services_request(address, token, service=None, enabled=None):
    path, data = "/api/services", None
    if service == "ir" and enabled is None:
        path += "/ir"
    elif service is not None:
        if service not in ("rf", "bt", "ir") or type(enabled) is not bool:
            raise ValueError("Expected an IR, RF or Bluetooth switch and a boolean.")
        path += f"/{service}-toggle"
        data = json.dumps({"enable": enabled}).encode()
    req = urllib.request.Request(address.rstrip("/") + path, data=data,
                                 headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
    if data is not None:
        req.add_header("Content-Type", "application/json")
    client = urllib.request.build_opener(_NoHubRedirect)
    try:
        with client.open(req, timeout=6) as response:
            reply = json.loads(response.read(65536))
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise HubError("The Hub refused access. Check the admin token in Backups.") from None
        if exc.code == 404:
            raise HubError("This Hub firmware does not offer service controls.") from None
        raise HubError(f"Hub services returned HTTP {exc.code}. Check the Hub status again.") from None
    except (ValueError, OSError, http.client.HTTPException):
        raise HubError("Could not verify the Hub settings. Check the Hub address and connection.") from None
    # IR reports partial results using ok=false. Check each emitter in ir_status.
    if not isinstance(reply, dict) or (reply.get("ok") is not True and service != "ir"):
        raise HubError("The Hub did not confirm its service settings.")
    return reply


def fetch_bundle(address, token, timeout=30):
    """(bundle dict, raw bytes, CRC header) from the Hub's settings export, without passwords."""
    url = address.rstrip("/") + "/export/bundle"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            crc = r.headers.get("X-Checksum-CRC32")
    except urllib.error.HTTPError as exc:
        msg = {401: "the Hub refused the token (401): create an admin access token in the Hub's web app",
               403: "the token isn't an administrator's (403)",
               409: "the Hub is busy with another export or import (409); trying again later"}.get(exc.code, f"HTTP {exc.code}")
        raise HubError(msg) from None
    except (urllib.error.URLError, OSError) as exc:
        raise HubError(f"couldn't reach the Hub at {address}: {getattr(exc, 'reason', exc)}") from None
    try:
        bundle = json.loads(raw)
    except ValueError:
        raise HubError("the Hub's answer wasn't JSON") from None
    if not isinstance(bundle, dict) or "devices" not in bundle:
        raise HubError("the Hub's answer isn't a settings bundle")
    return bundle, raw, crc


def backup_hub(store, address, token, kind, name="", force=False):
    """Save the Hub's settings. An automatic backup is skipped when nothing changed since the last one."""
    bundle, raw, crc = fetch_bundle(address, token)
    digest = bundle_digest(bundle)
    previous = store.list("hub")
    last = previous[0] if previous else None
    if kind == "auto" and not force and last and last.get("digest") == digest:
        return {"skipped": True, "digest": digest, "why": "no change since the last backup"}
    old = None
    if last and last.get("exists"):
        try:
            old = json.loads((store.folder("hub") / last["file"]).read_text("utf-8"))
        except (OSError, ValueError):
            old = None
    when = time.time()
    base = f"{stamp()}_{kind}" + (f"_{safe_name(name)}" if safe_name(name) else "")
    data_name = base + ".json"
    (store.folder("hub") / data_name).write_bytes(raw)
    meta = store.add("hub", kind, safe_name(name), data_name, {
        "when": when, "bytes": len(raw), "digest": digest, "crc32": crc,
        "changed": changed_sections(old, bundle) if old else None,
        "secrets_left_out": len(bundle.get("secrets_left_out", [])) if "secrets_left_out" in bundle else None})
    removed = store.prune("hub") if kind == "auto" else []
    return {"saved": meta, "removed": removed, "digest": digest}


# ------------------------------------------------------------------ the 950

def remote_command(size):
    if size not in REMOTE_SETS:
        raise ValueError("size must be settings, most or all")
    excl = " ".join(f"--exclude='{e}'" for e in REMOTE_EXCLUDE) if size == "most" else ""
    return f"cd /data && /data/busybox tar cf - {excl} {REMOTE_SETS[size]} 2>/dev/null"


def backup_remote(store, ssh_argv, size, kind, name="", info=None, stop=None):
    """Stream a tar of the 950's /data over SSH into a .tar.gz on this PC. Read only on the remote."""
    base = f"{stamp()}_{kind}_{size}" + (f"_{safe_name(name)}" if safe_name(name) else "")
    data_name = base + ".tar.gz"
    path = store.folder("950") / data_name
    part = path.with_suffix(".gz.part")
    t0 = time.monotonic()
    raw = 0
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(list(ssh_argv) + [remote_command(size)], stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=flags)
    with proc:  # closes the stdout/stderr pipes and reaps ssh, also after a kill
        try:
            with gzip.open(part, "wb", compresslevel=6) as out:
                while True:
                    if stop is not None and stop.is_set():
                        raise RuntimeError("stopped")
                    chunk = proc.stdout.read(65536)
                    if not chunk:
                        break
                    raw += len(chunk)
                    out.write(chunk)
            rc = proc.wait(timeout=30)
            err = proc.stderr.read().decode("utf-8", "replace").strip()
            if rc != 0 or raw < 1024:
                raise RuntimeError(f"the remote's tar failed (exit {rc}{': ' + err[:200] if err else ''})")
        except BaseException:
            proc.kill()
            part.unlink(missing_ok=True)
            raise
    os.replace(part, path)
    meta = store.add("950", kind, safe_name(name), data_name, dict(info or {}, **{
        "when": time.time(), "size": size, "label": REMOTE_LABEL[size], "tar_bytes": raw,
        "bytes": path.stat().st_size, "seconds": round(time.monotonic() - t0, 1)}))
    removed = store.prune("950") if kind == "auto" else []
    return {"saved": meta, "removed": removed}
