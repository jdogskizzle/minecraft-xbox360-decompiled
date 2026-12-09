#!/usr/bin/env bash
# Builds tools/xexpatch/xexpatch from XenonRecomp's XenonUtils (fetched into third_party/).
set -euo pipefail
root="$(cd "$(dirname "$0")/../.." && pwd)"
xr="$root/third_party/XenonRecomp"
if [ ! -d "$xr" ]; then
    git clone --depth 1 --recurse-submodules --shallow-submodules https://github.com/hedge-dev/XenonRecomp "$xr"
fi
tp="$xr/thirdparty"
# Local fixes to XenonRecomp's patcher (buffer sizing when the base image is larger than the patched one).
if git -C "$xr" apply --check "$root/tools/xexpatch/xex_patcher-fixes.patch" 2>/dev/null; then
    git -C "$xr" apply "$root/tools/xexpatch/xex_patcher-fixes.patch"
fi
${CC:-clang} ${CFLAGS:--O2} -c "$tp/libmspack/libmspack/mspack/lzxd.c" -I "$tp/libmspack/libmspack/mspack" -o /tmp/xexpatch_lzxd.$$.o
${CC:-clang} ${CFLAGS:--O2} -c "$tp/tiny-AES-c/aes.c" -o /tmp/xexpatch_aes.$$.o
${CXX:-clang++} -std=c++20 ${CXXFLAGS:--O2} -DNOMINMAX \
    -I "$xr/XenonUtils" -I "$tp/simde" -I "$tp/libmspack/libmspack/mspack" -I "$tp/tiny-AES-c" -I "$tp/TinySHA1" \
    "$root/tools/xexpatch/main.cpp" "$xr/XenonUtils/xex_patcher.cpp" "$xr/XenonUtils/memory_mapped_file.cpp" \
    /tmp/xexpatch_lzxd.$$.o /tmp/xexpatch_aes.$$.o -o "$root/tools/xexpatch/xexpatch"
rm -f /tmp/xexpatch_*.$$.o
echo "built $root/tools/xexpatch/xexpatch"
