# ng·pc

This is a desktop app for a Harmony Elite 950 running [Harmony-NG](https://github.com/Harmony-NG/harmony-ng), the open firmware for Logitech Harmony Hubs and remotes, allowing you (or an AI agent) to see the remote's exact screen on your PC and drive it with your mouse and keyboard, or from the command line, over the remote's USB Ethernet connection. It runs in its own Edge window and talks to Harmony-NG's input automation service on the remote.

<img width="880" height="1145" alt="ng·pc" src="docs/screenshot.png" />

The window displays your remote hardware using [Harmony-NX](https://github.com/DARKFiB3R/harmony-nx) (Gloss or Flat body, Shaded or Flat buttons), with the 950's live screen in its LCD at real size (240×320), and a debug console beside it. The console has three tabs: **Remote** (the controls below), **GitHub** (harmony-ng PRs, CI, reviews and releases, with alerts; see [The GitHub tab](#the-github-tab)) and **Backups** (the Hub's settings and the 950's files, saved on this PC; see [Backups](#backups)).

## Install

Download **`install-ng-pc.exe`** from the [latest release](https://github.com/DARKFiB3R/harmony-ng-pc-control/releases/latest), double-click it and press Enter to install. Open **ng-pc** from the Start menu.

The installer takes care of everything ng-pc needs, so you shouldn't need to worry about any of it:
- **Python 3.13**, from Microsoft's package manager (winget), if you don't have it already;
- **the WebView2 runtime** (the browser engine inside Edge, already part of Windows 10 and 11);
- **the ng-pc window program**, built by GitHub from this repository's source;
- **the Start menu entry**, which you can pin to Start or the taskbar.

No administrator rights are needed. Running it again updates ng-pc and keeps your settings, sign-ins and backups.

On first launch, ng-pc's **setup** walks you through the rest, one step at a time. Each step shows what it found with a green check and waits for you to click **Next**. Anything that can wait has **Later**, and tells you where to find that setting afterwards:
1. **Your remote's key:** found by itself once Harmony-NG's installer has set up your remote.
2. **Your Harmony-NG device:** plug the remote in by USB, now or later.
3. **Check the remote's firmware:** remote control uses the automation service built into Harmony-NG's firmware, so nothing is installed on the remote. If a remote was updated only over the air, setup asks you to run Harmony-NG's USB install once to add the client. On firmware without the service, ng-pc says to update and shows the remote's screen view only.
4. **Your Hub:** found on your network by itself.
5. **Hub backups:** paste an access token from the Hub's web app, or choose Later.
6. **Backups folder:** a sensible default, or one you choose.
7. **GitHub:** sign in on the GitHub page inside ng-pc, or choose Later.

If you leave steps for later, a *Setup: N steps left · Resume* line stays at the top of the window, and **Control panel › Setup** reopens the setup any time. No API keys are needed anywhere: ng-pc finds the Hub, the remote's key and your GitHub account by itself.

To try ng-pc without a remote, start it with a simulated 950: `py -3.13 pc_control.py --sim` in ng-pc's folder.

## Using it

- **On the screen:** click = tap, hold = long press, drag or flick = swipe, wheel = scroll. The remote acts when you let go; your drag keeps its timing, so a flick flies as far as it would under your finger.
- **On the remote's keys:** click them. Every key keeps its normal look; a key that needs pointing out has a glowing label or icon. Activities and Devices (green glow) act on the remote. The rocker and home keys (amber glow) act on the remote in Settings and Pairing. Every other key goes to the Hub over RF, so it's refused (with a line in Gestures) until you turn **RF keys** on; hover a key to see which kind it is. RF keys are off every time the app starts.
- **Keyboard** (while the Remote tab is showing): A = Activities, D = Devices, W = wake. With RF keys on: arrows = D-pad, Enter = OK, Esc = Exit, M = Menu.
- **Go to** opens one of 21 screens directly, without tapping through.
- If the remote's screen has gone dark, a click on it only wakes the remote. Click again to act. That way you never touch a screen you can't see.

## What the console shows

- **Link:** time for a state request there and back.
- **950 CPU:** the remote's CPU load, including what this app costs it, and **USB n/s**: the remote's USB interrupts a second (`musb-hdrc` in `/proc/interrupts`, read every 10 s). Under 100 is normal with this window open.
- **USB warning:** above 300 interrupts a second a banner says the remote is busy with USB. If Task Manager or TrafficMonitor is open on this PC it names it: while such an app runs, Windows asks the remote's USB adapter for its statistics hundreds of times a second, which slows the remote. The warning goes by the measured rate, so a build that doesn't poll (the patched TrafficMonitor) doesn't trigger it.
- **Screen:** live or off, and whether it's settled or moving.
- **Last frame:** compressed size, fetch time, age, and whether its hash matched.
- **Screen line** (under the meters): *live* when the remote's screen shows the real picture; *predicted* (amber) while it shows a page from the screen map; *waiting* (grey) after a tap on something the map hasn't seen yet; then how long the real picture took, and whether it matched the prediction. It also counts the pages and moves in the map.
- **Gestures:** newest first, the last 200, scrollable: the receipt `remote_ui` returned for each action: status, frames, the view afterwards and mismatches.
- **Log:** this app's log. *Show remote_ui log* adds the last 40 lines of the remote's own log.

**Settings** (saved in `settings.json`, except RF keys):
- **While moving:** how often frames come while the screen animates: *Settled only*, *2 fps* or *5 fps*. The settled frame is always fetched.
- **Outside changes:** how often the app looks for changes nobody at the PC made, such as the clock, a Hub sync or a real finger: every *2 s*, *10 s* or *Off*. A look costs the remote one hash of the screen (about 10–20 ms of its CPU); a frame is sent only if the screen changed.
- **Predicted screen:** *Off*, *Console line* (the default) or *Line + glow*, which also puts an amber (predicted) or grey (waiting) edge round the screen. See [The screen map](#the-screen-map).
- **Touch trail:** *On* or *Off*: the red line that follows the mouse while you press or drag on the screen.
- **Body** and **Buttons** change the remote's look.

**Tools:** *Save screenshot* writes the current frame to `shots/` as a PNG, *Copy screenshot* puts it on the clipboard, and *Refresh screen* fetches a fresh frame.

## The GitHub tab

The GitHub tab watches [Harmony-NG/harmony-ng](https://github.com/Harmony-NG/harmony-ng) (it moved there from `iranl/harmony-ng`) and your fork, and tells you when something worth your attention happens. It only reads: it never comments, labels, approves or merges by itself.

**Whose view it is.** The account you sign in to in the GitHub pane: the window reads the name from GitHub's page and remembers it. Until then, the GitHub CLI's active account, if `gh` is installed. No key is needed: Harmony-NG's PRs, reviews, CI, releases and issues are public, so without one the tab reads them anonymously, every 10 minutes, fetching PR details within GitHub's 60 requests an hour. If `gh` is signed in as that account, its token is used (checked to belong to it), checks can run every minute, and your GitHub notifications (mentions, review requests) are read too. Your fork is found by itself: `<you>/harmony-ng`, if it's a fork of Harmony-NG.

**When it checks.** Every minute, every 5 minutes or never (*Check now* any time), while the window is open, minimised included. Every request is conditional, and GitHub doesn't count an unchanged answer against the hourly limit: a check where nothing changed takes about 6–8 s in the background and costs nothing. The first check on a new PC reads every open PR's files and reviews (about 130 requests, 20–30 s).

**What's kept.** `github.sqlite` next to the app holds the history of events, your PR history, a daily count, hardware-test notes and the request cache. Changes made while the window was closed show up the next time it opens.

**The GitHub pane.** Links open in a pane under the lists, showing GitHub itself (or in your browser, with *In your browser*). Above it is a row of repo shortcuts: Harmony-NG and your fork to start with, and *+ Add repo* (owner/repo or a GitHub link) for any others; × removes one. With nothing open, the pane offers your fork, or Harmony-NG if you have none. The pane has *Back*, *Open in browser* and *Close*, and collapses like the other sections. Sign in to GitHub in the pane, once, to comment and review; every sign-in works there (password and two-factor, passkey, Google, Apple, single sign-on).

**Is signing in here safe?** As safe as signing in to GitHub in Edge. The pane is Microsoft's WebView2, the browser engine inside Edge, and GitHub runs in it as an ordinary page: nothing about GitHub is changed, blocked or worked around, so all of GitHub's own protections apply.
- Your password and codes go straight to GitHub over HTTPS. `pc_control.py` never sees them, and PC Control's page can't read the pane: they're separate views of separate sites.
- The sign-in is kept in the window's own folder, `.webview/` next to the app, encrypted by Windows as Edge's profiles are. It isn't your browser's profile, has no Microsoft account and doesn't sync, and the pane never offers to save passwords or form data. Delete the folder to sign out everywhere.
- A link you click to another site isn't opened in the pane: *Open this link in your browser?* asks first, then hands it to your normal browser. Sign-in pages GitHub sends you to (Google, Apple, your company's) open in the pane as part of signing in.

**Sub-tabs:**
- **For you:** your totals (open PRs, how many wait on you or on a reviewer, merged in 7 / 30 days and in all, median wait for a first review and median time to merge), the alerts you haven't opened, your open PRs and your PR history.
- **Timeline:** every event, newest first. Filter to *Alerts*, *Alerts and notices* or *Everything*.
- **Triage:** the maintainer's view. Repo totals (open PRs, opened and merged in 7 / 30 days, median time to merge, conflicts, PRs failing CI, CI runs awaiting approval, issues opened and closed) and the open PRs in columns: waiting on the maintainer, waiting on the author, needs a hardware test, ready to merge, blocked, the maintainer's own, drafts. Columns follow the repo's labels first, then reviews, conflicts and CI.
- **Overlaps:** files changed by two or more open PRs, most-shared first. Whoever merges second will likely hit a conflict. Docs and translation files (which nearly every PR touches) are hidden by default.
- **Release:** the latest release, how many PRs were merged since, main's CI, and draft release notes for everything merged since (grouped by label, else by the title's fix/feat/docs prefix). The notes credit people with links, not @mentions, so pasting them notifies nobody.
- **Hardware tests:** open PRs that change 950 remote or Hub code, or carry *needs Hub test*. Installing a PR's build on a device stays a manual step, with your OK each time. Here you record what you tested (Pass, Fail or Note, on the 950 or the Hub), optionally with the remote's current screen saved to `shots/pr-<number>/`, and *Copy report* gives you text to paste into the PR yourself.
- **Issues:** open issues with no reply yet, not labelled, waiting on the reporter, quiet for 14 days, and all of them.

**What alerts you** (red; a Windows notification if *Desktop alerts* is on):
- on your PRs: a review or comment from someone else, a label added or removed, CI failing, a new conflict with main, merged or closed;
- you're mentioned, assigned or asked to review;
- a new release.

**Notices** (amber, in the timeline): CI passing on your PR, a conflict resolved, another PR starting to change files your PR changes, CI failing on main. Everything else (other people's PRs, pushes, label changes, new commits on main) is listed quietly.

## The screen map

The real picture reaches the window a little after the remote has finished (the 950 has to read, hash and compress its screen first). To hide that wait, the window shows what it expects straight away and swaps in the real picture when it arrives.

- **It learns as you use it.** Each time the remote settles on a page, the picture is filed under that page's name, which comes from the remote's own state reply (view, settings page, menu, selection, scroll). Each tap, key or *Go to* jump is remembered as "on this page, this led to that page". Nothing extra is fetched from the remote for this.
- **Next time, the page appears at once,** with the status bar (signal, battery, clock) copied from the latest real picture. The console line says *predicted* until the real picture replaces it.
- **A page it hasn't seen** keeps the old screen, dimmed, with a ring where you tapped, until the real one arrives and joins the map.
- **Sideways swipes** (the home pages, settings pages) are learned like taps. While you drag sideways, the page the map expects slides in beside the current one; when you let go it shows in full until the real picture confirms it.
- **Up and down drags** move the list with the mouse (below the title bar) and keep it there until the real picture confirms where it stopped. Lists stop in different places each time, so the map doesn't predict them.
- **Keys that go to the Hub** (volume and the like) aren't predicted unless the map has seen them, so they don't dim the screen.
- **Go-to jumps** land on the same page from anywhere, so once a jump has been seen it's predicted from every page.
- **One set of pages per theme.** The remote's settings file says which theme it shows (the day or night theme when the theme schedule is on), and the map keeps the pages for each theme apart.
- **When the UI changes,** the next real picture replaces the stored page and the latest move wins. The map is `screen-map.sqlite` next to the app (`screen-map-sim.sqlite` with `--sim`).

**Knowing when it's out of date.** Each stored page remembers which `remote_ui` and which Hub settings it was seen under. The app checks the remote's `remote_ui` and settings file on every connect and every 5 minutes (two checksums; nothing is written), and the Hub's settings with each Hub backup. When something changed:
- a **banner** at the top of the Remote tab says what changed and how many pages it affects, with *Map the UI now* and *Later*;
- the **Screen line** turns amber ("map: 23 pages, 9 may be out of date") with a *Remap* link;
- if the window is in the background and desktop alerts are allowed (the GitHub tab's *Desktop alerts* switch), a **Windows notification** says the same;
- a guess shown from a page that may be out of date says so on the Screen line.

A new `remote_ui` makes every page suspect; a change to the Hub's settings only the pages that list activities or devices (Activities, Activity commands, Devices, Favourites); a new theme starts its own set. Pages that need a running activity (Activity commands, Numpad, Favourites, Gestures) are skipped when no activity is on; once you start one and land on such a page, the banner offers to map them.

**Map the UI** (the link at the end of the Screen line, the *Screen map* section of the Remote tab, or the banner) visits every screen so the map has them all: 19 *Go to* jumps, every device page, then the home pages by swiping left and right. It never taps: no activity, device, power, reboot or reset button is pressed. Then each device's page, by number, as many as the remote's own device list (`/data/remote_rf_config.json`, which the Hub syncs to it) has, named after them in the page list; if that file can't be read, it tries 1, 2, 3… until the remote refuses one: opening a device's page only shows its commands and sends nothing to the device. Left out: *Updates* (that page may start a check). Progress shows on a line under the Screen line, with *Stop*; your own clicks wait until it finishes. The *Screen map* section lists the stored pages for the current theme with their age; pages a jump has reached can be remapped on their own. *Forget the map* starts again from nothing.

## Backups

The **Backups** tab saves the Hub's settings and the 950's files to a folder on this PC (`hub\` and `950\` inside it), without passwords. The folder is `Documents\Harmony-NG backups` unless you set another under *Folder*. A compact panel on the Remote tab shows the last backup of each and has *Back up now*.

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
- With `--sim`, backups go to `sim-backups\` next to the app, against a simulated remote, and settings to `settings-sim.json`, so trying things never touches the real ones.

## How it works

- `pc_control.py` is a local bridge (127.0.0.1 only, with a random per-run token). It opens two persistent SSH sessions to the 950:
  - The **input** session runs one complete gesture or key press per `/tmp/ui_inject` call. The automation lease is held only while an action runs, so other tools (and Claude) can use the remote in between. A lost connection is never retried by replaying an action.
  - The **screen** session asks for the UI state and an MD5 of the displayed framebuffer page. If the hash differs from the frame the window shows, the 950 sends the page through BusyBox `lzop -1`. The bridge decodes it (`lzo1x.py`, pure Python) and checks the hash.
- **Connecting:** you can start the app before plugging the remote in. Until Windows gives the USB adapter `192.168.2.2`, the app checks for that address twice a second (on this PC only, nothing goes to the remote) and connects as soon as it appears. The log says how long after the link came up it connected.
- Nothing is written to the remote: ng-pc uses the firmware's own automation client, `/data/ui_inject`, which Harmony-NG's USB install puts there. (Only on earlier builds of DARKFiB3R's fork, which have the service but not the client, can setup put a helper in `/tmp`, checked by MD5 on the remote before use.) Frames are read the same way `ui_inject shot` reads them, but without taking the lease or waking the screen. A remote whose firmware has no automation service is shown view only.
- The window is `host/PCControlHost.exe`: PC Control's page and the GitHub pane are two WebView2 views in it, with their data in `.webview\` next to the app. It has its own taskbar button and the ng·pc icon. Without it, the page opens in an Edge (or Chrome) app window in its own bare profile, `.edge-harmony-ng\` next to the app, named harmony-ng. Your own browser profiles are never used. Add-ons, sync and Edge's automatic sign-in (`--disable-features=msImplicitSignin`) are off, so no account is attached and no welcome pages or second window open. Delete the folder any time; it's recreated on the next start.
- `web/` holds the window. `web/vendor/harmony-remote-ng/` is a copy of the card from [Harmony-NX](https://github.com/DARKFiB3R/harmony-nx) (formerly harmony-remote-ng) (MIT; see `SOURCE.txt` there).
- `github_watch.py` is the GitHub watcher: conditional REST requests (anonymous, or with the signed-in account's `gh` token), the rules that decide what's an alert, and `github.sqlite`. Start with `--no-github` to turn it off.
- `setup_check.py` is the setup's step model (local, read-only checks), and `hub_discovery.py` finds Harmony-NG Hubs on the local network (mDNS, `_harmony-ng._tcp`).
- `screen_map.py` is the screen map, and `backups.py` the Hub and 950 backups (see above).
- The icon, `web/icon.ico` (the window's and the Start menu shortcut's), shows ng·pc from 48 px up and, below that, ng over pc on a dark tile so it stays readable in a title bar. It follows the h·ng mark of [ha-harmony-ng](https://github.com/alexdelprete/ha-harmony-ng) and is set in Glacial Indifference Bold (SIL Open Font License). `tools/make_icon.py` redraws it from the font file.
- `tools/tour_every_page.py` visits every page of a running PC Control (jumps, swipes and keys; no taps) and prints, per move, whether the page was predicted and matched, with timings.
- `sim950.py` is the simulated 950. `test_pc_control.py` holds the host tests: `py -3.13 -B test_pc_control.py`.

## Security

Everything below is in place today.

**The installer**
- Needs no administrator rights and installs only for your Windows user.
- Installs Python from the official package with Microsoft's package manager, then checks that `python.exe` is signed by the Python Software Foundation before using it.
- Uses ng-pc's release zip only if its SHA-256 matches the value written into the installer when GitHub built the release. A changed or corrupted download is refused and nothing is installed.

**The release**
- Built on GitHub's own Windows machines, from the tagged commit's source, never on someone's PC.
- Carries signed build provenance (Sigstore), which proves which repository, commit and workflow built it. Check it yourself with `gh attestation verify ng-pc-<version>.zip --repo DARKFiB3R/harmony-ng-pc-control`.
- The build workflow has no permissions beyond creating the release and signing the provenance. Its actions are pinned to exact commits, and the unit tests run before anything is packaged.
- The window program's two packages (Microsoft.Web.WebView2 and Microsoft.NETFramework.ReferenceAssemblies) come only from nuget.org, at exact versions, checked against the hashes in `host/packages.lock.json`. Both are signed by Microsoft, and the release build checks those signatures.

**On your PC**
- The app's page is served on `127.0.0.1` only, with a random token each run, so other machines and other web pages can't reach it.
- The Hub's access token is stored encrypted for your Windows user (Windows data protection). It's never shown again, never sent to the window and never logged.
- ng-pc sends no telemetry. It talks only to your remote, your Hub and GitHub.

**The remote and the Hub**
- SSH uses Harmony-NG's own owner key, and the remote's identity is checked against Harmony-NG's own records of it. If a remote's key ever changes, ng-pc stops and explains why, and connects again only once you say it's your remote.
- Nothing is written to the remote: remote control uses the firmware's own client, and backups only read.
- RF keys (the keys that send commands to your devices through the Hub) are off every time ng-pc starts. *Map the UI* only opens screens and never taps anything.

**GitHub**
- The GitHub page inside ng-pc is Microsoft's WebView2, the engine inside Edge, so GitHub's own protections apply unchanged. Your password and codes go straight to GitHub, and ng-pc never sees them.
- The sign-in is kept in ng-pc's own folder, separate from your browser, with no Microsoft account, no sync and no saved passwords. Links to other sites ask first, then open in your normal browser.
- The GitHub tab only reads. It never comments, labels, approves or merges. A `gh` token is used only after it's checked to belong to the account you signed in with.

## Working on ng-pc

Run it from a checkout with `ng-pc.cmd` or `py -3.13 pc_control.py` (add `--sim` for the simulated 950). The tests are `py -3.13 -B test_pc_control.py`. The window program builds with the .NET SDK: `dotnet build -c Release host` (close ng-pc first: Windows won't replace a running program). A release is built by pushing a version tag (`v1.2.3`), which runs `.github/workflows/release.yml`.

## Limits

- The remote moves when you let go, not while you drag. A live drag needs a streaming-contact operation in the automation service.
- The window shows what the remote showed at the last check. Changes nobody at the PC made appear within the *Outside changes* interval.
- Frames taken while the screen moves can be caught mid-change. They're marked *changed while read* and fetched again at once.
