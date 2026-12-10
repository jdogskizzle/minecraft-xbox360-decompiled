#!/usr/bin/env bash
# Decompiles every function of the analysed program to C under $MCX_WORK_DIR/decomp
# (git-ignored: decompiled output is the game's code and must never be committed).
#   tools/decompile_all.sh [timeout_seconds]        full run
#   tools/decompile_all.sh retry [timeout_seconds]  retry only failures.tsv entries
# After a full run the output is committed to a local git repository in work/decomp/.git
# (no remote, never pushed). Set MCX_DECOMP_HISTORY=0 to skip.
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
grep -aq 'SCRIPT ERROR' "$work/decomp.log" && exit 1

# Local, never-pushed history of the decompiled output: snapshot after each full run.
# (The output is the game's code; this repository must never get a remote.)
if [ "${1:-}" != retry ] && [ "${MCX_DECOMP_HISTORY:-1}" = 1 ]; then
    out="$work/decomp"
    if [ ! -d "$out/.git" ]; then
        git -C "$out" init -q
        printf 'Local history of the decompiled output. Contains game code: never add a remote or push.\n' > "$out/.git/description"
    fi
    if [ -n "$(git -C "$out" remote)" ]; then
        echo "refusing to snapshot: $out has a git remote; the decompiled output must stay local" >&2
        exit 1
    fi
    git -C "$out" add -A
    if ! git -C "$out" diff --cached --quiet; then
        src_rev="$(git -C "$root" rev-parse --short HEAD 2>/dev/null || echo unknown)"
        git -C "$out" commit -q -m "Decompile at tooling $src_rev: $(cat "$out/summary.txt")"
        echo "snapshot: $(git -C "$out" log --oneline -1)"
    else
        echo "snapshot: no changes"
    fi
fi
