#!/bin/bash
# DrvFs does case-insensitive lookups. Firmware assets use Linux semantics.
set -euo pipefail
umask 077
exe="$PWD/sim950"
cd /tmp
session=$(mktemp -d /tmp/ngpc-lcd.XXXXXXXXXX)
case "$session" in /tmp/ngpc-lcd.??????????) ;; *) exit 3 ;; esac
trap 'rm -rf -- "$session"' EXIT
tar --no-same-owner --no-same-permissions -xf "$NGPC_PROFILE" -C "$session"
cd "$session"
tar -xzf "$(dirname "$exe")/stock.tgz"
# Run the renderer from the Linux filesystem alongside its profile.
install -m 700 -- "$exe" ./sim950
./sim950
