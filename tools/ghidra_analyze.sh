#!/usr/bin/env bash
# Imports the decrypted XEX into a Ghidra project under $MCX_WORK_DIR/ghidra and runs
# full auto-analysis headless. Open the project afterwards with third_party/ghidra/ghidraRun.
#   tools/ghidra_analyze.sh [XEX]   (default: the MCX_TARGET build, see lib/ghidra_env.sh)
set -euo pipefail
. "$(dirname "$0")/lib/ghidra_env.sh"
xex="${1:-$target_xex}"
[ -f "$xex" ] || { echo "missing $xex: run tools/build_xex.sh first" >&2; exit 1; }
proj="$target_project"
mkdir -p "$proj"
rtti_out="$work/rtti_classes.tsv"; [ "$MCX_TARGET" = tu75 ] || rtti_out="$work/rtti_classes_$MCX_TARGET.tsv"
symbol_steps=()
if [ "$target_symbols" = 1 ]; then  # the symbol files are for the TU75 build's addresses
    symbol_steps=(-postScript ApplyVslotNames.java "$root/symbols/tu75_vslots.tsv" -postScript ImportSymbols.java "$root/symbols/tu75.tsv")
fi
field_steps=()
if [ "$target_symbols" = 1 ]; then  # field names go onto the class layouts, so after those
    field_steps=(-postScript ApplyFieldNames.java "$root/symbols/tu75_fields.tsv" "$rtti_out")
fi
if [ -f "$root/symbols/${MCX_TARGET}_jumptables.tsv" ]; then
    symbol_steps+=(-postScript ApplyJumpTables.java "$root/symbols/${MCX_TARGET}_jumptables.tsv")
fi
run_limited "$root/third_party/ghidra/support/analyzeHeadless" "$proj" MinecraftX360 \
    -import "$xex" -overwrite -loader XEXLoaderWVLoader \
    -scriptPath "$root/tools/ghidra_scripts" -preScript EnableXexAnalyzers.java -postScript RecoverRttiClasses.java "$rtti_out" -postScript RecoverCtorsDtors.java -postScript NameRuntimeHelpers.java "${symbol_steps[@]}" -postScript BuildClassTypes.java -postScript BuildClassLayouts.java "${field_steps[@]}" -postScript ProgramStats.java \
    -log "$proj/analyze.log" -scriptlog "$proj/script.log" 2>&1 | tee "$proj/headless.out"
# analyzeHeadless exits 0 even when a script throws; treat that as a failure.
if grep -aq 'SCRIPT ERROR' "$proj/headless.out"; then
    grep -a -A3 'SCRIPT ERROR' "$proj/headless.out" >&2
    exit 1
fi
grep -ah -E 'rtti:|ctor/dtor:|helpers:|vslots:|symbols:|jumptables:|types:|layouts:|fields:|functions=' "$proj/script.log" | tail -12
