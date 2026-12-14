#!/usr/bin/env bash
# Applies the symbol files to the existing Ghidra project without re-importing or re-analysing
# (about 1-2 minutes instead of a full ghidra_analyze.sh run): slot names, the symbol database,
# then class/vtable types so vtable field names follow. Use after editing symbols/*.tsv; a full
# ghidra_analyze.sh is only needed when the analysis scripts themselves change.
set -euo pipefail
. "$(dirname "$0")/lib/ghidra_env.sh"
[ "$MCX_TARGET" = tu75 ] || { echo "apply_names.sh applies the TU75 symbol files; MCX_TARGET must be tu75" >&2; exit 1; }
# Java-derived prototypes (tools/java/prototypes.py writes them; optional). Class types run
# before them (class structures for pointer types) and again after (typed vtable fields).
proto_steps=()
[ -f "$work/prototypes.tsv" ] && proto_steps=(-postScript ApplyPrototypes.java "$work/prototypes.tsv")
run_limited "$root/third_party/ghidra/support/analyzeHeadless" "$target_project" MinecraftX360 \
    -process "$target_program" -noanalysis \
    -scriptPath "$root/tools/ghidra_scripts" \
    -postScript ApplyVslotNames.java "$root/symbols/tu75_vslots.tsv" \
    -postScript ImportSymbols.java "$root/symbols/tu75.tsv" \
    -postScript BuildClassTypes.java \
    "${proto_steps[@]}" \
    -postScript BuildClassTypes.java \
    -postScript ApplyFieldNames.java "$root/symbols/tu75_fields.tsv" "$work/rtti_classes.tsv" \
    -log "$target_project/apply.log" -scriptlog "$target_project/apply_script.log" > "$target_project/apply.out" 2>&1
if grep -aq 'SCRIPT ERROR' "$target_project/apply.out"; then grep -a -A3 'SCRIPT ERROR' "$target_project/apply.out" >&2; exit 1; fi
grep -ah -E 'vslots:|symbols:|types:|prototypes:|fields:' "$target_project/apply_script.log" | tail -6 | sed 's/^.*INFO  //'
