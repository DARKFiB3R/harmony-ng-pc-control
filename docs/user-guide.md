# ng·pc v2.0.2 user guide

[Back to the README](../README.md)

## Install and set up

1. On Windows, download **install-ng-pc*.exe** from the [v2.0.2 release](https://github.com/DARKFiB3R/harmony-ng-pc-control/releases/tag/v2.0.2). Double-click it and press **Enter**. The installer verifies the ZIP, uses winget to install missing Python 3.13 and WebView2 dependencies, and adds **ng·pc** to Start.
2. Open **ng·pc**. **Setup** looks for the owner key created by the [Harmony-NG](https://github.com/Harmony-NG/harmony-ng) installer. Choose **I have a key file** if you keep it elsewhere.
3. Connect your 950 by USB and click **Next** as each check passes. If detection stalls, wake the screen and check that the cable carries data. If Setup reports **View only**, follow its firmware instructions for live control.
4. Select your Hub. For Hub backups, create an administrator access token in the Hub web app and save it in Setup. Check the backup folder and optionally sign in to GitHub. Choose **Later** where offered and reopen **Setup** to finish.

## Remote input

On **Remote**, use **Remote input** to switch between **Safe** and **Active**. ng·pc starts in **Safe** on first use. It remembers your choice, including **Active**, when you restart.

| What you want to do | What to select |
| --- | --- |
| Explore cached menus and try hardware buttons locally | Choose **Safe**. If a map is available, it opens automatically. |
| Watch the live LCD without controlling the 950 | In **Safe**, choose **Watch live**. With no cache, **Safe · Watch live** opens automatically. Choose **Remap** to build a map. |
| Return to the map from the live view | Choose **Navigate cached UI** in **Safe**. |
| Control the connected 950 | Choose **Active**. Touch gestures and hardware keys can start Activities and control devices. |

Switching modes clears queued gestures and held keys. **Safe** also turns off **Keep awake**. **Hub services** controls the Hub independently, so those switches can still change its operation in Safe.

Click to tap, hold for a long press, drag or flick to swipe, and use the wheel to scroll. A manual click or swipe that starts on a sleeping LCD only wakes it. The next gesture is sent normally. On **Remote**, press **A** for Activities, **D** for Devices or **W** to wake. Select **?** for more shortcuts.

### Repeatable swipe tests

Open **Remote controls → Auto swipe**, choose a preset, and click **Run**. **Left and right round trip** works well from Activities. **Rapid reversals** changes direction before the handset has time to settle. **Up and down** is useful on a paged Activities screen or in Settings.

The preset starts from the current LCD page. In **Active**, it wakes the screen if needed and sends the swipes to the 950. In the **Safe** cached view, it runs locally. **Stop auto swipe** ends the remaining preset gestures. Commands the bridge has already accepted can still finish.

The System log shows an `LCD #…` entry for each Active swipe. ng·pc also writes `pc-control-events.jsonl` beside the app. Join `receipt`, `bridge_timing`, and `lcd_timing` records using their session and gesture number. Use `auto_run` to find the swipes belonging to one preset. A preview can finish before the verified handset frame arrives. The log records both timings and whether the predicted destination matched.

## Cached navigation and Remap

On Windows, local simulation requires WSL 2 with x86-64 Ubuntu installed as `Ubuntu`. Automatic handset detection and clearly named simulator folders for each model are planned for a future release.

1. Let your 950 finish syncing with the Hub, then connect it over USB.
2. Open **Remote → Screen settings → Remap**. ng·pc pauses interaction, reads changed display files and verifies the new cache. Your Remote input setting is preserved. You can skip making a manual backup.
3. Once mapping finishes, select **Safe** if needed. Wait for **Cached** to appear, then unplug the remote and try taps, swipes and keys locally. Simulated actions stay on the PC.
4. After changing activities or artwork, sync the 950 and run **Remap** again. If verification fails, ng·pc keeps the previous working cache. Check USB, the owner key and Ubuntu before retrying.

If you already have a local 950 backup in the configured backup folder, choose **Try local backup** in **Safe** to build the initial cache from it. **Forget the map** clears the local profile and live prediction history.

Remap refreshes the local renderer’s display files. Active swipe previews also use a separate cache of verified handset pages and transitions. ng·pc learns those transitions as you navigate. It can preload a learned route and preview consecutive swipes while the handset processes them in order.

## GitHub pane controls

On **GitHub**, select **Links open here** and open a pull request or repository. Sign in inside the pane to comment or review. **Check now** refreshes the lists.

- **Dock right** keeps GitHub beside the remote while you switch tabs.
- **Detach** moves the page into its own window. Use **Show window** on the GitHub tab to bring it forward.
- **Return to tab** puts the page back under the lists.
- **Back** revisits the previous page. **Close** clears the current page.
- **Open in browser** sends the current page to your browser. Select **In your browser** for future links.
