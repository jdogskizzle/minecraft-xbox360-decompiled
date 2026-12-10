#!/usr/bin/env bash
# Extracts the 4J renderer's shaders from the TU75 executable (10 vertex shaders, one per
# vertex format, and the pixel shader table) and translates each to HLSL with XenosRecomp
# (third_party/XenosRecomp, built with tools/recomp/build.sh's toolchain image), as readable
# references for the PC renderer's own shaders. Output stays in $MCX_WORK_DIR/shaders.
set -euo pipefail
. "$(dirname "$0")/../lib/ghidra_env.sh"
xr="$root/third_party/XenosRecomp"
recomp="$xr/build/XenosRecomp/XenosRecomp"
[ -x "$recomp" ] || { echo "build XenosRecomp first (third_party/XenosRecomp/build)" >&2; exit 1; }
out="$work/shaders"
mkdir -p "$out"

# shader tables read by the renderer's setup (TU75 Function_82A09DB8)
python3 -I - "$work/default_tu75.exe" "$out" <<'PY'
import struct, sys
img, out = open(sys.argv[1], 'rb').read(), sys.argv[2]
u32 = lambda a: struct.unpack_from('>I', img, a - 0x82000000)[0]
for kind, table, count in (('vs', 0x82C4B098, 10), ('ps', 0x82C4B0C0, 16)):
    for i in range(count):
        p = u32(table + 4 * i)
        if p:
            open(f'{out}/{kind}{i:02}.bin', 'wb').write(img[p - 0x82000000:p - 0x82000000 + 0x4000])
PY

cpus="$(( ${MCX_CPU_QUOTA%\%} / 100 ))"
for f in "$out"/*.bin; do
    docker run --rm --cpus="$cpus" --memory="$MCX_MEMORY_MAX" -u "$(id -u):$(id -g)" \
        -v "$root:$root" -v "$work:$work" mcx-toolchain \
        "$recomp" "$f" "${f%.bin}.hlsl" "$xr/XenosRecomp/shader_common.h" \
        || echo "XenosRecomp failed on $(basename "$f") (exit $?)" >&2
done
