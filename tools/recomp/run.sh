#!/usr/bin/env bash
# Feasibility run: recompile the TU75 executable to C++ with XenonRecomp. Output is generated
# from the user's copy of the game and stays in $MCX_WORK_DIR/recomp (git-ignored).
set -euo pipefail
. "$(dirname "$0")/../lib/ghidra_env.sh"
out="$work/recomp"; mkdir -p "$out/ppc"
cp "$root/tools/recomp/tu75.toml.in" "$out/tu75.toml"
xr="$root/third_party/XenonRecomp"
docker run --rm --cpus="$(( ${MCX_CPU_QUOTA%\%} / 100 ))" --memory="$MCX_MEMORY_MAX" -u "$(id -u):$(id -g)" \
    -v "$root:$root" -v "$work:$work" -w "$out" mcx-toolchain sh -c "
    '$xr/build/XenonAnalyse/XenonAnalyse' '$work/default_tu75.xex' switch_tables.toml &&
    '$xr/build/XenonRecomp/XenonRecomp' tu75.toml '$xr/XenonUtils/ppc_context.h'"
