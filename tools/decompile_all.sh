#!/usr/bin/env bash
# Decompiles every function of the analysed program to C under $MCX_WORK_DIR/decomp
# (git-ignored: decompiled output is the game's code and must never be committed).
#   tools/decompile_all.sh [timeout_seconds]        full run
#   tools/decompile_all.sh retry [timeout_seconds]  retry only failures.tsv entries
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
[ -f "$root/config.env" ] && { set -a; . "$root/config.env"; set +a; }
: "${MCX_WORK_DIR:?set MCX_WORK_DIR (see config.example.env)}"
work="$(cd "$root" && realpath -m "$MCX_WORK_DIR")"
args=("$work/decomp")
if [ "${1:-}" = retry ]; then
    args+=("${2:-600}" "only-failed=$work/decomp/failures.tsv")
else
    args+=("${1:-120}")
fi
export JAVA_HOME="$root/third_party/jdk" GHIDRA_HEADLESS_MAXMEM="${GHIDRA_HEADLESS_MAXMEM:-20G}"
"$root/third_party/ghidra/support/analyzeHeadless" "$work/ghidra" MinecraftX360 \
    -process default_tu75.xex -noanalysis -readOnly \
    -scriptPath "$root/tools/ghidra_scripts" -postScript DecompileAll.java "${args[@]}" 2>&1 \
    | tee "$work/decomp.log" | grep -a --line-buffered -E 'decompile:|SCRIPT ERROR' | sed -u 's/ (GhidraScript).*//'
grep -aq 'SCRIPT ERROR' "$work/decomp.log" && exit 1 || true
