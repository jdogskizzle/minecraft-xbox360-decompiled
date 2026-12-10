#!/usr/bin/env bash
# Imports the decrypted XEX into a Ghidra project under $MCX_WORK_DIR/ghidra and runs
# full auto-analysis headless. Open the project afterwards with third_party/ghidra/ghidraRun.
#   tools/ghidra_analyze.sh [XEX]   (default: $MCX_WORK_DIR/default_tu75.xex)
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
[ -f "$root/config.env" ] && { set -a; . "$root/config.env"; set +a; }
: "${MCX_WORK_DIR:?set MCX_WORK_DIR (see config.example.env)}"
work="$(cd "$root" && realpath -m "$MCX_WORK_DIR")"
xex="${1:-$work/default_tu75.xex}"
[ -f "$xex" ] || { echo "missing $xex: run tools/build_xex.sh first" >&2; exit 1; }
mkdir -p "$work/ghidra"
export JAVA_HOME="$root/third_party/jdk" PATH="$root/third_party/jdk/bin:$PATH"
export GHIDRA_HEADLESS_MAXMEM="${GHIDRA_HEADLESS_MAXMEM:-16G}"
"$root/third_party/ghidra/support/analyzeHeadless" "$work/ghidra" MinecraftX360 \
    -import "$xex" -overwrite -loader XEXLoaderWVLoader \
    -scriptPath "$root/tools/ghidra_scripts" -preScript EnableXexAnalyzers.java -postScript RecoverRttiClasses.java "$work/rtti_classes.tsv" -postScript RecoverCtorsDtors.java -postScript NameRuntimeHelpers.java -postScript ApplyVslotNames.java "$root/symbols/tu75_vslots.tsv" -postScript ImportSymbols.java "$root/symbols/tu75.tsv" -postScript BuildClassTypes.java -postScript BuildClassLayouts.java -postScript ProgramStats.java \
    -log "$work/ghidra/analyze.log" -scriptlog "$work/ghidra/script.log" 2>&1 | tee "$work/ghidra/headless.out"
# analyzeHeadless exits 0 even when a script throws; treat that as a failure.
if grep -aq 'SCRIPT ERROR' "$work/ghidra/headless.out"; then
    grep -a -A3 'SCRIPT ERROR' "$work/ghidra/headless.out" >&2
    exit 1
fi
grep -ah -E 'rtti:|ctor/dtor:|helpers:|vslots:|symbols:|types:|layouts:|functions=' "$work/ghidra/script.log" | tail -11
