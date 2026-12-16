#!/usr/bin/env bash
# Builds both runtimes and runs the harness on the given classes, printing only problems and the totals.
#   tools/rewrite/check.sh [runs] Class [Class ...]
set -u
cd "$(dirname "$0")/../.."
runs=600
[[ $1 =~ ^[0-9]+$ ]] && { runs=$1; shift; }
out=$(bash tools/recomp/build_runtime.sh 2>&1) || true
errors=$(grep -E "error[: ]|Traceback|SystemExit|could be several|functions with that name|has no" -A4 <<<"$out" | head -30 | cut -c1-260)
[[ -n $errors ]] && { echo "$errors"; echo "BUILD FAILED"; exit 1; }
out=$(MCX_HARNESS_BUILD=1 bash tools/recomp/build_runtime.sh 2>&1) || true
errors=$(grep -E "error[: ]|Traceback" -A6 <<<"$out" | head -30 | cut -c1-300)
[[ -n $errors ]] && { echo "$errors"; echo "HARNESS BUILD FAILED"; exit 1; }
for c in "$@"; do
    out=$(MCX_HARNESS_ONLY="$c::" bash tools/recomp/run_harness.sh "$runs" "${MCX_CHECK_SECONDS:-900}" 2>&1)
    grep -E "DIFFERENT|needs a world|methods:" <<<"$out" | sed "s/^/$c  /" | cut -c1-400
    grep -q "methods:" <<<"$out" || { echo "$c  NO RESULT: the run did not finish; last line:"; tail -2 <<<"$out" | cut -c1-300; }
done
