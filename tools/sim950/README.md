# sim950 build recipe

How `offline950/sim950` (the offline 950 LCD renderer) is built from Harmony-NG source.
These files are build inputs only and are left out of the release ZIP.

| | |
|---|---|
| Source | harmony-ng `c78ec955ff95632569ba41450a16ccb003c09aed` ("Settings swipes step from the focus shown before the touch"), branch `handset/main-port` on DARKFiB3R/harmony-ng |
| Compiler | GCC Ubuntu 13.3.0-6ubuntu2~24.04.2 (WSL Ubuntu 24.04, native x86-64) |
| Staging path | `/tmp/ngpc-neon.rdtcfAFZ` (gcc embeds it in `__FILE__` strings, so a rebuild must reuse it) |
| Expected SHA-256 | `915223ecbf7cdeed0b02bf770b4380a365b87a5200842d54662c6e674f1948a2` |

## Files

- `all.sh` copies the firmware `payload/source` and `tools/remote_{render,simulator}` into a `/tmp/ngpc-neon.*` stage, then runs `quick.sh`.
- `quick.sh` runs `buildsim.sh` in that stage and copies `sim/sim950` back.
- `buildsim.sh` compiles `remote/*.c`, `render_state.c` and the patched `host.c` natively with gcc.
- `patch_host.py` patches `host.c`: RF writes are discarded, firmware updates are blocked, settings actions that would change the device show "Offline preview", and settings are read from `./data`.
- `driver.c` is appended to `host.c`. It adds a seccomp filter that denies sockets, exec, fork, kill, file deletion/renaming and writable opens.
- `rebuild-sim950.sh` reproduces the binary in fresh `/tmp` dirs from a `git archive` of the source commit and compares it with `cmp`.

## Rebuild and check

In WSL, from this repo:

```sh
bash tools/sim950/rebuild-sim950.sh /path/to/harmony-ng
```

If the harmony-ng checkout is a Windows git worktree, WSL's git can't open it. Make the archive on Windows and pass the tar instead:

```sh
git -C <harmony-ng checkout> archive -o src.tar c78ec955ff95632569ba41450a16ccb003c09aed   # Windows
bash tools/sim950/rebuild-sim950.sh /mnt/c/.../src.tar                                      # WSL
```

It prints `IDENTICAL` when the rebuild matches `offline950/sim950`. To build from a different commit, set `COMMIT=<sha>`; the result will differ, so update this file and the binary together.

Updating `sim950` changes its SHA-256, which `offline_map.py` uses as the cache engine stamp, so users' offline caches are rebuilt once on the first run after an update.
