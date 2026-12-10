#!/usr/bin/env bash
# Writes hand-made names from the Ghidra project back to symbols/tu75.tsv (close the
# project in the Ghidra GUI first). Review with `git diff symbols/` and commit.
set -euo pipefail
. "$(dirname "$0")/lib/ghidra_env.sh"
run_limited "$root/third_party/ghidra/support/analyzeHeadless" "$work/ghidra" MinecraftX360 \
    -process default_tu75.xex -noanalysis -readOnly \
    -scriptPath "$root/tools/ghidra_scripts" -postScript ExportSymbols.java "$root/symbols/tu75.tsv" 2>&1 \
    | grep -a -E 'symbols:|ERROR' | sed 's/ (GhidraScript).*//'
