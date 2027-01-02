# ng·pc

**ng·pc** was built to make life a little easier for anyone contributing to the ongoing development of Harmony-NG. It lets you mirror and control a Harmony Elite 950 running Harmony-NG firmware from a Windows PC over USB *(currently the only supported remote)*—so you can preview firmware changes and UI updates in real time without constantly disconnecting and reconnecting your remote.

Two modes are available:

- **Active:** The remote's LCD screen is mirrored live, and all keys, commands, and Activities are sent to the Hub and perform their actions as expected.
- **Safe:** Explore all screens and menus offline via a mapped copy of your interface—without sending commands to your devices or triggering Activities *(or switch to **Watch live** for view-only mirroring of the connected remote)*.


**[Download ng·pc v2.0.4 for Windows](https://github.com/DARKFiB3R/harmony-ng-pc-control/releases/tag/v2.0.4)** · **[User guide](docs/user-guide.md)** · **[Feature List](#feature-list)**

## Quick start

1. Download `install-ng-pc*.exe` from the release, run it and press **Enter**. Open **ng·pc** from Start.
2. Connect the 950 with a USB data cable. Follow **Setup** to check your Harmony-NG owner key and firmware. Choose **Later** for optional steps.
3. On **Remote**, check **Remote input**. **Safe** opens your cache if available. Without a map, you’ll see **Safe · Watch live**. Choose **Remap** under **Screen settings** to build a cache or switch to **Active** to control the connected 950.

To explore your own menus offline, see [Cached navigation and Remap](docs/user-guide.md#cached-navigation-and-remap).

<img width="880" alt="ng·pc Remote tab in Safe mode with cached commands" src="docs/screenshot.png?v=82955e80" />

## Feature List

| Feature | What it does |
| --- | --- |
| **Live Screen Mirroring & Safe Input** | Choose **Safe** for local navigation or view-only mirroring and **Active** for live control. (see details below) |
| **Cached Navigation & Remap** | Explore mapped menus offline without sending commands or starting Activities. (see details below) |
| **Built-in 950 Simulator** | Test controls and backups from a source checkout without a physical remote. (see details below) |
| **The GitHub Tab** | Follow Harmony-NG pull requests, reviews, hardware tests and releases alongside the remote. (see details below) |
| **Automated Hub & 950 Backups** | Save Hub settings and 950 files on your PC automatically or on demand. (see details below) |
| **Setup, USB Auto-Connect & Hub Discovery** | Check your setup, connect the 950 over USB and find Harmony-NG Hubs on your network. (see details below) |

<details>
<summary><strong>View Live Screen Mirroring & Safe Input details</strong></summary>

ng·pc mirrors the 950’s LCD live over USB. It reads the displayed framebuffer without changing the picture, waking the screen or taking control of the remote. The live status bar shows the connection state and, when available, the `remote_ui` process ID (PID) and automation helper version.

Use **Remote input** to switch modes. ng·pc remembers the selection across restarts.

- **Safe** keeps taps, swipes and keys local. Choose **Watch live** for view-only USB mirroring or **Navigate cached UI** to return to the map. Without a cache, Safe opens the live view and offers **Remap**.
- **Active** mirrors the screen live and sends gestures and hardware buttons to the 950. Power, Volume and the D-pad can control real devices. Screen taps can start Activities.

</details>

<details>
<summary><strong>View Cached Navigation & Remap details</strong></summary>

1. Let the 950 sync with the Hub, then connect it by USB. On **Remote**, open **Screen settings** and choose **Remap**.
2. Remap pauses interaction while ng·pc reads the remote’s configuration and changed display files over USB. Once mapping finishes, choose **Safe** if needed and wait for the **CACHED** badge before unplugging the remote.
3. Explore the mapped screens and menus offline. Taps, swipes and key presses stay on the PC, so they can’t send device commands or start Activities. If a page is missing, reconnect the 950 and run **Remap** after syncing.

In **Safe**, choose **Watch live** to see the connected remote or **Navigate cached UI** to return to the map.

**Verify page predictions.** With ng·pc running and the map ready, run `py -3.13 tools/tour_every_page.py <token> <number of devices>` from the checkout. Use the window URL’s `t=` value for the token. The tour navigates the running session using page jumps, swipes and the Activities and Devices keys. It reports each prediction, whether it matched the actual screen and how long the move took.

</details>

<details>
<summary><strong>View Built-in 950 Simulator details</strong></summary>

From a source checkout, run `py -3.13 pc_control.py --sim`. ng·pc starts `sim950.py` as a virtual 950 so you can explore the interface, try the controls and test backup workflows without physical hardware.

The simulator uses `settings-sim.json` for configuration and saves backups in `sim-backups` beside the app by default. Keep the default folder to try creating and deleting test backups separately from your real backups.

The Windows installer omits this development tool.

</details>

<details>
<summary><strong>View The GitHub Tab details</strong></summary>

<img width="880" alt="ng·pc GitHub tab with alerts, pull requests and the GitHub pane" src="docs/screenshot-github.png?v=41aee280" />

Follow [Harmony-NG](https://github.com/Harmony-NG/harmony-ng) development inside ng·pc. Choose **Every 1 min**, **5 min** or **Off** for automatic checks. Anonymous checks run at most every 10 minutes. Select **Check now** to refresh at any time and enable **Desktop alerts** if you’d like notifications.

- **For you** shows your open upstream pull requests (PRs), how many are waiting on you or waiting on review or merge, drafts and merges in the past 7 and 30 days. It also shows the median wait for a first review and median time to merge.
- Unread alerts in **For you** flag label changes such as `+needs main merge`, new conflicts with `main` on your PRs and new releases. Open an alert to follow it or choose **Mark all read** to clear the unread list.
- **Timeline** shows recent events. **Triage** groups PRs by what needs to happen next. Look for badges such as **CI passing**, **950 remote** and **needs Hub test**, plus counts of changed files, additions and deletions.
- **Overlaps** links open PRs that change the same code files. Follow the PR links to compare changes. The **shares code with** line on a PR lists the related PR numbers.
- **Release** lists PRs merged since the latest release and lets you copy draft release notes. **Hardware tests** lets you record test results and copy a report for a PR. **Issues** lists open issues.

**Browse GitHub alongside the remote.** Choose **Links open here** to use the built-in GitHub pane. GitHub runs in a separate WebView2 view, isolated from the ng·pc interface. Sign in there to comment or review. Use **+ Add repo** to add repository tabs, **Dock right** to keep GitHub beside the remote or **Detach** to move it into a separate window. Choose **Return to tab** to bring it back. **Open in browser** opens the current page externally. Choose **In your browser** for future links.

</details>

<details>
<summary><strong>View Automated Hub & 950 Backups details</strong></summary>

The **Backups** tab saves the Hub's settings and the 950's files to a folder on this PC (`hub` and `950` inside it), without passwords. The folder is `Documents\Harmony-NG backups` unless you set another under *Folder*. Use the overview at the top of **Backups** for quick backups and recent results.

- **Hub:** the settings bundle the Hub exports (`GET /export/bundle`: devices, activities, settings, mappings, keys), with passwords and keys left out as the Hub does by default. It needs the Hub's address and an **admin access token** (`pat_…`). *How to make an access token* in the Backups tab walks through it: the Hub's web app › Settings › Users and access › Access tokens › Make an access token, role Administrator. The token is stored in `hub-token.bin`, encrypted for your Windows user (Windows data protection), and never shown again or sent to the window.
  - *Daily, if changed* (the default) or *Weekly, if changed*: an automatic backup is saved only when the Hub's settings differ from the last backup (the export's own time stamp is ignored). The list says which sections changed.
  - The newest **10** automatic backups are kept. Backups you make with *Back up now* (optionally named) are never removed for you.
- **950:** a `.tar.gz` of the remote's `/data`, read over SSH with the remote's own `tar`. Nothing is written to the remote. Sizes measured on 24 Dec 2026:
  - *Settings* (about 4.7 MB): the settings files, themes, assets and resources;
  - *Most* (12.9 MB, the default; about 7 MB compressed, 9 s): all of `/data` except the old `remote_ui.bak.*` copies;
  - *Everything* (26.7 MB).
  - *Weekly + after changes* (the default): weekly, and soon after the app notices a new `remote_ui` or a changed settings file. Only while the remote is connected and not being mapped. The newest **5** automatic backups are kept.
- Each backup is a data file with a `.meta.json` note beside it (when, kind, name, size, what changed, and for the 950 which `remote_ui` it was). *Open folder* opens the folder; *delete* removes a backup after asking.
- **Restoring** isn't in the app yet. A Hub backup is the file the Hub's own *Restore* page takes; a 950 backup is a normal tar archive.
- When Harmony-NG's encrypted GitHub gist backups ([PR #1110](https://github.com/Harmony-NG/harmony-ng/pull/1110)) reach your Hub, they'll be listed here too.

</details>

<details>
<summary><strong>View Setup, USB Auto-Connect & Hub Discovery details</strong></summary>

- **Setup** guides you through read-only checks for the Harmony-NG owner key, the remote’s SSH host fingerprint and firmware automation support. If the fingerprint changes, verify which remote is connected before accepting the new key. Firmware without the automation service supports view-only mirroring.
- **USB auto-connect** works even if you open ng·pc before plugging in the 950. ng·pc checks the PC’s local adapters twice a second until Windows assigns `192.168.2.2` to the USB adapter, then connects automatically.
- **Hub discovery** finds Harmony-NG Hubs on your LAN via mDNS (`_harmony-ng._tcp`). Select your Hub in **Setup** or enter its address manually.

</details>

## How it works

- `pc_control.py` is a local bridge (127.0.0.1 only, with a random per-run token). It opens two persistent SSH sessions to the 950:
  - The **input** session runs one complete gesture or key press per `/tmp/ui_inject` call. The automation lease is held only while an action runs, so other tools (and Claude) can use the remote in between. A lost connection is never retried by replaying an action.
  - The **screen** session asks for the UI state and an MD5 of the displayed framebuffer page. If the hash differs from the frame the window shows, the 950 sends the page through BusyBox `lzop -1`, or `gzip -1` where its BusyBox has no `lzop` (upstream Harmony-NG's does not). The bridge decodes it (`lzo1x.py`, pure Python, or `zlib`) and checks the hash.
- **Connecting:** you can start the app before plugging the remote in. Until Windows gives the USB adapter `192.168.2.2`, the app checks for that address twice a second (on this PC only, nothing goes to the remote) and connects as soon as it appears. The log says how long after the link came up it connected.
- Nothing is written to the remote: ng·pc uses the firmware's own automation client, `/data/ui_inject`, which Harmony-NG's USB install puts there. (Only on earlier builds of DARKFiB3R's fork, which have the service but not the client, can setup put a helper in `/tmp`, checked by MD5 on the remote before use.) Frames are read the same way `ui_inject shot` reads them, but without taking the lease or waking the screen. A remote whose firmware has no automation service is shown view only.
- The window is `host/PCControlHost.exe`: PC Control's page and the GitHub pane are two WebView2 views in it, with their data in `.webview` next to the app. It has its own taskbar button and the ng·pc icon. Without it, the page opens in an Edge (or Chrome) app window in its own bare profile, `.edge-harmony-ng` next to the app, named harmony-ng. Your own browser profiles are never used. Add-ons, sync and Edge's automatic sign-in (`--disable-features=msImplicitSignin`) are off, so no account is attached and no welcome pages or second window open. Delete the folder any time; it's recreated on the next start.
- `web/` holds the window. `web/vendor/harmony-remote-ng/` is a copy of the card from [Harmony-NX](https://github.com/DARKFiB3R/harmony-nx) (formerly harmony-remote-ng) (MIT; see `SOURCE.txt` there).
- `github_watch.py` is the GitHub watcher: conditional REST requests (anonymous, or with the signed-in account's `gh` token), the rules that decide what's an alert, and `github.sqlite`. Start with `--no-github` to turn it off.
- `setup_check.py` is the setup's step model (local, read-only checks), and `hub_discovery.py` finds Harmony-NG Hubs on the local network (mDNS, `_harmony-ng._tcp`).
- `screen_map.py` is the screen map, and `backups.py` the Hub and 950 backups (see above).
- The icon, `web/icon.ico` (the window's and the Start menu shortcut's), shows ng·pc from 48 px up and, below that, ng over pc on a dark tile so it stays readable in a title bar. It follows the h·ng mark of [ha-harmony-ng](https://github.com/Harmony-NG/ha-harmony-ng) and is set in Glacial Indifference Bold (SIL Open Font License). `tools/make_icon.py` redraws it from the font file.
- `tools/tour_every_page.py` visits every page of a running PC Control (jumps, swipes and keys; no taps) and prints, per move, whether the page was predicted and matched, with timings.
- `test_pc_control.py` holds the host tests: `py -3.13 -B test_pc_control.py`.

## Security

Everything below is in place today.

**The installer**
- Needs no administrator rights and installs only for your Windows user.
- Installs Python from the official package with Microsoft's package manager, then checks that `python.exe` is signed by the Python Software Foundation before using it.
- Uses ng·pc's release zip only if its SHA-256 matches the value written into the installer when GitHub built the release. A changed or corrupted download is refused and nothing is installed.

**The release**
- Built on GitHub's own Windows machines, from the tagged commit's source, never on someone's PC.
- Carries signed build provenance (Sigstore), which proves which repository, commit and workflow built it. Check it yourself with `gh attestation verify ng-pc-<version>.zip --repo DARKFiB3R/harmony-ng-pc-control`.
- The build workflow has no permissions beyond creating the release and signing the provenance. Its actions are pinned to exact commits, and the unit tests run before anything is packaged.
- The window program's two packages (Microsoft.Web.WebView2 and Microsoft.NETFramework.ReferenceAssemblies) come only from nuget.org, at exact versions, checked against the hashes in `host/packages.lock.json`. Both are signed by Microsoft, and the release build checks those signatures.

**On your PC**
- The app's page is served on `127.0.0.1` only, with a random token each run, so other machines and other web pages can't reach it.
- The Hub's access token is stored encrypted for your Windows user (Windows data protection). It's never shown again, never sent to the window and never logged.
- ng·pc sends no telemetry. It talks only to your remote, your Hub and GitHub.

**The remote and the Hub**
- SSH uses Harmony-NG's own owner key, and the remote's identity is checked against Harmony-NG's own records of it. If a remote's key ever changes, ng·pc stops and explains why, and connects again only once you say it's your remote.
- Nothing is written to the remote: remote control uses the firmware's own client, and backups only read.
- **Remote input** defaults to **Safe** on first use. If you close ng·pc in **Active**, it reopens in **Active**. Switch to **Safe** to discard pending input and turn off **Keep awake**. Remap temporarily blocks input and preserves the current mode. **Hub services** controls the Hub independently in either mode.

**GitHub**
- The GitHub page inside ng·pc is Microsoft's WebView2, the engine inside Edge, so GitHub's own protections apply unchanged. Your password and codes go straight to GitHub, and ng·pc never sees them.
- The sign-in is kept in ng·pc's own folder, separate from your browser, with no Microsoft account, no sync and no saved passwords. Links to other sites ask first, then open in your normal browser.
- The GitHub watcher only reads. Actions you take on GitHub in the pane use your signed-in account. A `gh` token is used only after it's checked to belong to the account you signed in with.

## Working on ng·pc

Run it from a checkout with `ng-pc.cmd` or `py -3.13 pc_control.py`. The tests are `py -3.13 -B test_pc_control.py`. The window program builds with the .NET SDK: `dotnet build -c Release host` (close ng·pc first: Windows won't replace a running program). A release is built by pushing a version tag (`v1.2.3`), which runs `.github/workflows/release.yml`.

## Limits

- The remote moves when you let go, not while you drag. A live drag needs a streaming-contact operation in the automation service.
- The window shows what the remote showed at the last check. Changes nobody at the PC made appear within the *Check remote* interval.
- Frames taken while the screen moves can be caught mid-change. They're marked *changed while read* and fetched again at once.
