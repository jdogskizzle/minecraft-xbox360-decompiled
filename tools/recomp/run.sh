#!/usr/bin/env bash
# Recompile the TU75 executable to C++ with XenonRecomp. Output is generated from the user's
# copy of the game and stays in $MCX_WORK_DIR/recomp (git-ignored).
set -euo pipefail
. "$(dirname "$0")/../lib/ghidra_env.sh"
xr="$root/third_party/XenonRecomp"
[ -x "$xr/build/XenonRecomp/XenonRecomp" ] || "$root/tools/recomp/build.sh"
out="$work/recomp"; rm -rf "$out/ppc"; mkdir -p "$out/ppc"
cp "$root/tools/recomp/tu75.toml.in" "$out/tu75.toml"
# jump tables: our scanner, since XenonAnalyse's fixed patterns do not match this game
# (it also emits explicit bounds for switch functions .pdata gets wrong, using Ghidra's function
# starts from the decompile in $MCX_WORK_DIR/decomp; they go into [main])
python3 -I -c 'import sys; sys.path.insert(0, sys.argv[1]); from decomp import functions
print("\n".join(a for n, a, t in functions()))' "$root/tools/analysis" > "$out/function_starts.txt"
python3 -I "$root/tools/recomp/switch_tables.py" "$work/default_tu75.exe" "$out/switch_tables.toml" "$out/function_starts.txt" > "$out/functions.toml"
python3 -I - "$out/tu75.toml" "$out/functions.toml" <<'PY'
import sys
cfg, fns = open(sys.argv[1]).read(), open(sys.argv[2]).read()
open(sys.argv[1], 'w').write(cfg.replace('invalid_instructions = [', fns + '\ninvalid_instructions = [', 1))
PY
docker run --rm --cpus="$(( ${MCX_CPU_QUOTA%\%} / 100 ))" --memory="$MCX_MEMORY_MAX" -u "$(id -u):$(id -g)" \
    -v "$root:$root" -v "$work:$work" -w "$out" mcx-toolchain \
    "$xr/build/XenonRecomp/XenonRecomp" tu75.toml "$xr/XenonUtils/ppc_context.h"
