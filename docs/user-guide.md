# ng·pc v0.2.2 user guide

[Back to the README](../README.md)

## Install and set up

1. On Windows, download **install-ng-pc.exe** from the [v0.2.2 release](https://github.com/DARKFiB3R/harmony-ng-pc-control/releases/tag/v0.2.2). Double-click it and press **Enter**. The installer verifies the ZIP, uses winget to install missing Python 3.13 and WebView2 dependencies, and adds **ng-pc** to Start.
2. Open **ng-pc**. **Setup** looks for the owner key created by the [Harmony-NG](https://github.com/Harmony-NG/harmony-ng) installer. Choose **I have a key file** if you keep it elsewhere.
3. Connect your 950 by USB and click **Next** as each check passes. If detection stalls, wake the screen and check that the cable carries data. If Setup reports **View only**, follow its firmware instructions for live control.
4. Select your Hub. For Hub backups, create an administrator access token in the Hub web app and save it in Setup. Check the backup folder and optionally sign in to GitHub. Choose **Later** where offered and reopen **Setup** to finish.

## PC input and live control

**PC input starts on.** Check the switches on **Remote** before clicking the handset. **Hub keys** starts off. Turning it on lets key presses reach real devices through the Hub.

| What you want to do | What to select |
| --- | --- |
| Explore menus locally | Turn **PC input** off. The cached view opens. |
| Watch the connected remote without sending gestures | From the cached view, choose **Watch live**. Look for **Live · PC input off**. |
| Go back to the simulation | Choose **Navigate cached UI** while input is off. |
| Control the connected remote | Turn **PC input** on. This returns to live control. |

Turning **PC input** off also turns off **Hub keys** and **Keep awake**. The **Hub services** switches control the Hub itself. Leave them alone when you only want to change how ng·pc handles input.

Click to tap, hold for a long press, drag or flick to swipe, and use the wheel to scroll. A click on a dark live screen wakes it first. On **Remote**, press **A** for Activities, **D** for Devices or **W** to wake. Select **?** for more shortcuts.

## Cached navigation and Remap

Every copy of ng·pc includes the 950 simulator. On Windows, local simulation requires WSL 2 with x86-64 Ubuntu installed as `Ubuntu`. Automatic handset detection and clearly named simulator folders for each model are planned for a future release.

1. Let your 950 finish syncing with the Hub, then connect it over USB.
2. Open **Remote → Screen settings → Remap**. ng·pc locks PC input off, reads changed display files and verifies the new cache. You can skip making a manual backup.
3. Wait for **Cached** to appear. You can now unplug the remote and try taps, swipes and keys locally. Simulated actions stay on the PC.
4. After changing activities or artwork, sync the 950 and run **Remap** again. If verification fails, ng·pc keeps the previous working cache. Check USB, the owner key and Ubuntu before retrying.

If you already have a local 950 backup in the configured backup folder, ng·pc can build the initial cache from it. **Forget the map** clears the local profile and live prediction history.

## GitHub pane controls

On **GitHub**, select **Links open here** and open a pull request or repository. Sign in inside the pane to comment or review. **Check now** refreshes the lists.

- **Dock right** keeps GitHub beside the remote while you switch tabs.
- **Detach** moves the page into its own window. Use **Show window** on the GitHub tab to bring it forward.
- **Return to tab** puts the page back under the lists.
- **Back** revisits the previous page. **Close** clears the current page.
- **Open in browser** sends the current page to your browser. Select **In your browser** for future links.
