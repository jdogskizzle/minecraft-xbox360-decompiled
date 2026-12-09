#!/usr/bin/env bash
# Writes hand-made names from the Ghidra project back to symbols/tu75.tsv (close the
# project in the Ghidra GUI first). Review with `git diff symbols/` and commit.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
[ -f "$root/config.env" ] && { set -a; . "$root/config.env"; set +a; }
: "${MCX_WORK_DIR:?set MCX_WORK_DIR (see config.example.env)}"
work="$(cd "$root" && realpath -m "$MCX_WORK_DIR")"
export JAVA_HOME="$root/third_party/jdk" GHIDRA_HEADLESS_MAXMEM="${GHIDRA_HEADLESS_MAXMEM:-16G}"
"$root/third_party/ghidra/support/analyzeHeadless" "$work/ghidra" MinecraftX360 \
    -process default_tu75.xex -noanalysis -readOnly \
    -scriptPath "$root/tools/ghidra_scripts" -postScript ExportSymbols.java "$root/symbols/tu75.tsv" 2>&1 \
    | grep -a -E 'symbols:|ERROR' | sed 's/ (GhidraScript).*//'
