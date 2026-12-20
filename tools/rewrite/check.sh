#!/usr/bin/env bash
# Builds the harness executable and runs the differential test on the given classes or methods, printing only
# problems and the totals.
#   tools/rewrite/check.sh [runs] Class|Class::method [Class|Class::method ...]
# Only the changed files are compiled (objects are kept between runs), so after a small edit a check is a short
# compile, a link, and then the test itself; naming methods (Class::method) tests just those. MCX_CHECK_FULL=1 also
# builds the normal executable (to see that it still compiles).
set -u
cd "$(dirname "$0")/../.."
runs=600
# the source keeps no bare numbers: name any the generators or a spec left (tools/rewrite/tidy.py), and stop if some remain
python3 -I tools/rewrite/tidy.py || { echo "BUILD FAILED: bare numbers (see above)"; exit 1; }
[[ $1 =~ ^[0-9]+$ ]] && { runs=$1; shift; }
if [[ -n ${MCX_CHECK_FULL:-} ]]; then
    out=$(bash tools/recomp/build_runtime.sh 2>&1) || true
    errors=$(grep -E "error[: ]|Traceback|SystemExit|could be several|functions with that name|has no" -A4 <<<"$out" | head -30 | cut -c1-260)
    [[ -n $errors ]] && { echo "$errors"; echo "BUILD FAILED"; exit 1; }
fi
out=$(MCX_HARNESS_BUILD=1 bash tools/recomp/build_runtime.sh 2>&1) || true
errors=$(grep -E "error[: ]|Traceback|SystemExit|could be several|functions with that name|has no" -A6 <<<"$out" | head -30 | cut -c1-300)
[[ -n $errors ]] && { echo "$errors"; echo "BUILD FAILED"; exit 1; }
for c in "$@"; do
    filter=$c; [[ $c == *::* ]] || filter="$c::"
    out=$(MCX_HARNESS_ONLY="$filter" bash tools/recomp/run_harness.sh "$runs" "${MCX_CHECK_SECONDS:-900}" 2>&1)
    grep -E "DIFFERENT|needs a world|methods:" <<<"$out" | sed "s/^/$c  /" | cut -c1-400
    [[ -n ${MCX_HARNESS_DEBUG:-} ]] && grep -aE "harness: (calls|call [0-9]+:)" <<<"$out" | cut -c1-900
    grep -q "methods:" <<<"$out" || { echo "$c  NO RESULT: the run did not finish; last line:"; tail -2 <<<"$out" | cut -c1-300; }
done
