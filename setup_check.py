"""First-run setup for ng-pc: checks each thing the app needs and reports it as a step.

This is the step model behind the welcome setup in the window. Every check here is
local and read-only (files in the .ssh folder, the bridge's own connection state,
settings), so the window can ask for it as often as it likes. The one action that
writes to the remote, installing the input helper, lives in pc_control.py and runs
only when the user presses Install.

Steps, in order: the remote's key, the remote on USB, the remote's helper, the Hub,
Hub backups, the backups folder, GitHub, done. Each reports a state:
  ok        done; the window shows a green check and the details
  missing   needs the user; the window explains how to fix it
  waiting   nothing to do yet (the remote isn't plugged in)
  view_only the remote's firmware has no automation service: watching works, control doesn't
A step the user put off also carries later=True; the window then says where to find the setting.
"""
import hashlib
import os
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
REMOTE_ADDRESS = "192.168.2.1"
SERVICE_SOCKET = "harmony-ng.remote-input.v1"     # remote_ui's automation service (abstract socket)

# The input helper ng-pc installs on the remote, in /tmp (a restart of the remote removes it).
# Built from DARKFiB3R/harmony-ng handset/main-port tools/remote_automation/ui_inject.c (0b5312a82).
HELPER_FILE = HERE / "remote" / "ui_inject.armv5"
HELPER_SHA256 = "3aba0df00d9a1edae4c8f841e80f094fe7d3b22462fc331aaf8ce9a8da406832"
HELPER_MD5 = "965160825ad96dc58c3ccc92b6c87d72"   # what the remote's BusyBox can check (it has no sha256sum)

INSTALL_GUIDE = "https://github.com/Harmony-NG/harmony-ng#readme"   # where Harmony-NG's installer is explained
STEPS = ("key", "remote", "helper", "hub", "hub_backups", "backups_folder", "github", "done")
CAN_WAIT = {"key", "remote", "helper", "hub", "hub_backups", "github"}   # steps with a Later button
WHERE = {   # where each setting lives once setup is closed
    "key": "Control panel › Setup",
    "remote": "ng-pc connects whenever you plug the remote in",
    "helper": "Control panel › Setup",
    "hub": "Backups tab › Hub › Address",
    "hub_backups": "Backups tab › Hub › Access token",
    "backups_folder": "Backups tab › Folder",
    "github": "GitHub tab › sign in on the GitHub page",
}


def ssh_dir():
    return Path(os.environ.get("PCC_SSH_DIR") or Path.home() / ".ssh")


def find_key(folder=None, chosen=""):
    """The SSH key for the remote: the one the user chose, else Harmony-NG's installer's key
    (harmony_owner_ed25519, else the newest harmony_owner_* file, as Harmony-NG's own tools pick)."""
    folder = Path(folder) if folder else ssh_dir()
    if chosen:
        p = Path(chosen)
        return {"found": p.is_file(), "path": str(p), "name": p.name, "chosen": True}
    best = folder / "harmony_owner_ed25519"
    if not best.is_file():
        try:
            keys = [p for p in folder.glob("harmony_owner_*") if p.is_file() and p.suffix != ".pub"]
        except OSError:
            keys = []
        best = max(keys, key=lambda p: p.stat().st_mtime) if keys else None
    if not best:
        return {"found": False, "path": "", "name": "", "chosen": False, "folder": str(folder)}
    return {"found": True, "path": str(best), "name": best.name, "chosen": False, "folder": str(folder)}


def known_hosts_files(folder=None):
    """Where the remote's host key is recorded. Harmony-NG's tools keep 192.168.2.1 in
    harmony_ng_known_hosts_remotes (older releases used harmony_ng_known_hosts); ng-pc reads
    both and records a new remote in the first, as those tools do."""
    folder = Path(folder) if folder else ssh_dir()
    return [folder / "harmony_ng_known_hosts_remotes", folder / "harmony_ng_known_hosts"]


def forget_remote_host_key(folder=None):
    """Forget the recorded host key of 192.168.2.1, so the next connection records the remote's
    current one. Only on the user's say-so: a re-flashed or different remote has a new key, and
    every remote answers at this address over its own cable."""
    removed = []
    for f in known_hosts_files(folder):
        if f.is_file():
            r = subprocess.run(["ssh-keygen", "-R", REMOTE_ADDRESS, "-f", str(f)], capture_output=True, text=True,
                               creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            if r.returncode == 0 and "updated" in (r.stdout + r.stderr):
                removed.append(f.name)
            old = f.with_name(f.name + ".old")      # ssh-keygen keeps a copy; the recorded key is in it
            old.unlink(missing_ok=True)
    return removed


def helper_bytes():
    """The bundled helper, refused if it isn't the exact file this version of ng-pc ships."""
    data = HELPER_FILE.read_bytes()
    if hashlib.sha256(data).hexdigest() != HELPER_SHA256 or hashlib.md5(data).hexdigest() != HELPER_MD5:
        raise ValueError(f"{HELPER_FILE.name} doesn't match the copy ng-pc ships; reinstall ng-pc")
    return data


def helper_install_script(md5):
    """Shell for the remote: write the helper to a private temp name, check its md5, then
    move it into place, the same way 950ui.py install does."""
    return ("set -e; umask 077; s=/tmp/ui_inject.new.$$; trap 'rm -f $s' EXIT; "
            f"cat > $s; test \"$(/data/busybox md5sum $s | /data/busybox cut -d' ' -f1)\" = {md5}; "
            "chmod 700 $s; mv -f $s /tmp/ui_inject; /data/busybox md5sum /tmp/ui_inject")


def build(ctx):
    """The setup steps from a context dict (pc_control.py fills it; tests pass a fake):
    key, link (bool), connected (bool), status, hello (dict), hostkey_changed (bool),
    helper_version, hub_address, hubs (list or None), token_set (bool), backup_root,
    backup_root_default (bool), github_user, later (set of step ids)."""
    later = set(ctx.get("later") or ())
    steps = []

    def add(sid, state, title, detail="", **extra):
        steps.append(dict(id=sid, state=state, title=title, detail=detail, can_later=sid in CAN_WAIT,
                          later=sid in later and state not in ("ok", "view_only"), where=WHERE.get(sid, ""), **extra))

    key = ctx.get("key") or {}
    if key.get("found"):
        add("key", "ok", "Your remote's key", f"Found {key['name']} in {'the file you chose' if key.get('chosen') else 'your .ssh folder'}.",
            path=key.get("path"))
    else:
        add("key", "missing", "Your remote's key",
            "The file you chose isn't there any more." if key.get("chosen") else "",
            folder=key.get("folder", ""))

    hello = ctx.get("hello") or {}
    if ctx.get("hostkey_changed"):
        add("remote", "missing", "Waiting for your Harmony-NG device", "", hostkey=True)
    elif ctx.get("connected"):
        add("remote", "ok", "Your Harmony-NG device",
            f"Connected over USB. remote_ui {hello.get('ui_pid') and 'running' or 'not running'}"
            f"{', theme ' + hello['theme'] if hello.get('theme') else ''}.")
    else:
        add("remote", "waiting", "Waiting for your Harmony-NG device", "", link=bool(ctx.get("link")))

    # Remote control: firmware with the automation service ships its own client (/usr/bin/ui_inject),
    # and ng-pc pushes nothing. Pushing ng-pc's helper is a legacy path for earlier fork builds only.
    title = "Check the remote's firmware"
    update = ("Update your remote's firmware to use remote control. Until then ng-pc shows your remote's "
              "screen view only; everything else in ng-pc works.")
    if not ctx.get("connected"):
        add("helper", "waiting", title, "Checked once your remote is connected.")
    elif hello.get("service") == "0":
        add("helper", "view_only", title, update)
    elif hello.get("version") == ctx.get("helper_version"):
        add("helper", "ok", title, "Remote control is built into your remote's firmware." if hello.get("builtin") == "yes"
            else "Remote control works: ng-pc's input helper is on the remote and the automation service answers.")
    elif hello.get("builtin") != "yes" and HELPER_FILE.is_file():
        add("helper", "missing", title,
            "This firmware has the automation service but not its own client. ng-pc can put its small input helper "
            "on the remote: it goes in the remote's temporary folder, so a restart removes it, and ng-pc puts it back "
            "when it reconnects.")
    else:
        # The service is there but its client isn't: a remote updated only over the air. Harmony-NG's
        # USB install puts the client in /data.
        add("helper", "missing", title,
            "Your remote's firmware has remote control, but its client comes with Harmony-NG's USB install, not the "
            "wireless update. Connect the remote by USB once, run Harmony-NG's installer, then return here: this "
            "step checks again by itself.", usb_client=True)

    hubs = ctx.get("hubs")
    if ctx.get("hub_address"):
        add("hub", "ok", "Your Hub", f"Using {ctx['hub_address']}.")
    else:
        add("hub", "missing", "Your Hub", "", hubs=hubs)

    if ctx.get("token_set") and ctx.get("hub_address"):
        add("hub_backups", "ok", "Hub backups", "An access token is saved, encrypted for your Windows user.")
    else:
        add("hub_backups", "missing", "Hub backups", "", needs_hub=not ctx.get("hub_address"))

    add("backups_folder", "ok", "Backups folder", ctx.get("backup_root", ""), default=bool(ctx.get("backup_root_default")))

    if ctx.get("github_user"):
        add("github", "ok", "GitHub", f"Signed in as {ctx['github_user']}.")
    else:
        add("github", "missing", "GitHub", "")

    # Steps still to do. The helper waits on the remote, so it isn't counted twice.
    left = [s["id"] for s in steps if s["state"] in ("missing", "waiting") and s["id"] not in ("backups_folder", "helper")
            or s["id"] == "helper" and s["state"] == "missing"]
    steps.append({"id": "done", "state": "ok", "title": "Done", "detail": "", "can_later": False, "where": "", "left": left})
    return {"steps": steps, "left": left}
