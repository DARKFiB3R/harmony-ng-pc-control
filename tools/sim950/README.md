# sim950 build recipe

How `offline950/sim950` (the offline 950 LCD renderer) is built from Harmony-NG source.
These files are build inputs only and are left out of the release ZIP.

| | |
|---|---|
| Source | harmony-ng `83d0b9b59c4cf87f03b92955616c702512320658` ("fix(rf): move the home grid to free RF numbers and complete its API docs"), branch `feat/menu-styles` on DARKFiB3R/harmony-ng |
| Compiler | GCC Ubuntu 13.3.0-6ubuntu2~24.04.2 (WSL Ubuntu 24.04, native x86-64) |
| Staging path | `/tmp/ngpc-neon.8gP8NoKr` (gcc embeds it in `__FILE__` strings, so a rebuild must reuse it) |
| Expected SHA-256 | `281147bb1b74af07d00f6e88553bd8c98db93cf2bdc349dda75b92c3d29817f8` |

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
git -C <harmony-ng checkout> archive -o src.tar 83d0b9b59c4cf87f03b92955616c702512320658   # Windows
bash tools/sim950/rebuild-sim950.sh /mnt/c/.../src.tar                                      # WSL
```

It prints `IDENTICAL` when the rebuild matches `offline950/sim950`. To build from a different commit, set `COMMIT=<sha>`; the result will differ, so update this file and the binary together.

Updating `sim950` changes its SHA-256, which `offline_map.py` uses as the cache engine stamp, so users' offline caches are rebuilt once on the first run after an update.
