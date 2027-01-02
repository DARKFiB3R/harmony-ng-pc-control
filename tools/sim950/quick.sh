set -eu
base="$1"
tmp=$(cat "$base/sim/cache")
cd "$tmp"
cp "$base/driver.c" "$base/patch_host.py" .
sed -e 's@^cd .*@cd sim@' -e 's/ -w / -w /' "$base/buildsim.sh" | tr -d '\r' >compile
bash compile "$tmp" "$tmp" >errors 2>&1 || { cat errors | cut -c1-160 | head -25; exit 1; }
cp sim/sim950 "$base/sim/sim950"
