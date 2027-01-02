#!/bin/bash
# Rebuild offline950/sim950 from Harmony-NG 83d0b9b59 with the scripts in this folder,
# and check the result byte for byte against the committed binary.
#
# Run inside WSL (Ubuntu 24.04, GCC 13.3.0-6ubuntu2~24.04.2):
#   bash tools/sim950/rebuild-sim950.sh <harmony-ng checkout, or a tar of `git archive 83d0b9b59`>
#
# Pass the tar when the checkout is a Windows git worktree, which WSL's git can't open.
# Reads the source and this folder; writes only under /tmp, and removes it at the end unless KEEP=1.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
SRC="$1"
COMMIT=${COMMIT:-83d0b9b59c4cf87f03b92955616c702512320658}
EXPECT="$HERE/../../offline950/sim950"
# gcc embeds the staging path in __FILE__ strings, so reuse the path of the original build.
D=/tmp/ngpc-neon.8gP8NoKr
[ -e "$D" ] && { echo "refusing: $D exists"; exit 2; }
B=$(mktemp -d /tmp/ngpc-rebuild.XXXXXXXX)
cleanup() { rc=$?; [ "${KEEP:-0}" = 1 ] || rm -rf "$B" "$D"; exit $rc; }
trap cleanup EXIT

mkdir -p "$B/sim" "$B/src"
cp "$HERE"/{quick.sh,buildsim.sh,driver.c,patch_host.py,all.sh} "$B/"
if [ -f "$SRC" ]; then
    tar -xf "$SRC" -C "$B/src"
else
    git -C "$SRC" archive --format=tar "$COMMIT" | tar -xf - -C "$B/src"
fi

# all.sh, with its mktemp replaced by the fixed path
mkdir -p "$D"/{payload/source,tools,sim}
echo "$D" >"$B/sim/cache"
cp -r "$B/src/payload/source/remote" "$D/payload/source/"
cp "$B/src"/payload/source/*.{h,c} "$D/payload/source/"
cp -r "$B/src/payload/source/vendor" "$D/payload/source/"
cp -r "$B/src/tools/remote_render" "$B/src/tools/remote_simulator" "$D/tools/"
bash "$B/quick.sh" "$B"

gcc --version | head -1
sha256sum "$B/sim/sim950" "$EXPECT"
if cmp "$B/sim/sim950" "$EXPECT"; then echo "IDENTICAL"; else echo "DIFFERENT"; exit 1; fi
