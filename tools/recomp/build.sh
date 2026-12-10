#!/usr/bin/env bash
# Builds XenonRecomp (fetched into third_party/ by tools/xexpatch/build.sh) in the toolchain
# container, with the instructions this game uses that upstream does not implement, and
# counter branches (bdz, bdnz...) into a neighbouring function emitted as tail calls.
set -euo pipefail
. "$(dirname "$0")/../lib/ghidra_env.sh"
xr="$root/third_party/XenonRecomp"
[ -d "$xr" ] || "$root/tools/xexpatch/build.sh"
patch="$root/tools/recomp/xenonrecomp-instructions.patch"
if git -C "$xr" apply --check "$patch" 2>/dev/null; then git -C "$xr" apply "$patch"; fi
docker run --rm --cpus="$(( ${MCX_CPU_QUOTA%\%} / 100 ))" --memory="$MCX_MEMORY_MAX" -u "$(id -u):$(id -g)" \
    -v "$root:$root" -w "$xr" mcx-toolchain sh -c '
    cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_C_COMPILER=clang -DCMAKE_CXX_COMPILER=clang++ >/dev/null &&
    ninja -C build XenonRecomp | tail -1'
