set -eu
d=$(mktemp -d /tmp/ngpc-neon.XXXXXXXX)
echo "$d" >"$2/sim/cache"
mkdir -p "$d"/{payload/source,tools,sim}
cp -r "$1/payload/source/remote" "$d/payload/source/"
cp "$1"/payload/source/*.{h,c} "$d/payload/source/"
cp -r "$1/payload/source/vendor" "$d/payload/source/"
cp -r "$1/tools/remote_render" "$1/tools/remote_simulator" "$d/tools/"


bash "$2/quick.sh" "$2"
