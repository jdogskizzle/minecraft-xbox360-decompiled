#!/usr/bin/env bash
# Differential test of the rewritten game source: the game's original code against the rewrite, on
# identical artificial objects (see sdk/include/mcx/harness.h). No world, no window.
#   tools/recomp/run_harness.sh [runs per method, default 200] [seconds to allow, default 600]
# Extra variables: MCX_HARNESS_ONLY=<text> (only methods with this in the name), MCX_HARNESS_SEED=<n>,
# MCX_HARNESS_VERBOSE=1, MCX_HARNESS_HANG=<ms without progress that count as hanging>, MCX_HARNESS_REACH=<bytes put
# back behind each pointer between the two versions>, MCX_HARNESS_NEUTRAL=1 (the object is none of its class: for factories), MCX_HARNESS_TRACE=1, MCX_HARNESS_DEBUG=1. Needs the harness build: MCX_HARNESS_BUILD=1 tools/recomp/build_runtime.sh (without it the callees run for real only). Exit status 1 if any method differs.
set -euo pipefail
root="$(cd "$(dirname "$0")/../.." && pwd)"
. "$root/tools/lib/ghidra_env.sh"
work="${MCX_WORK:-$root/work}"
scratch="$(mktemp -d "$work/trace/user_harness.XXXXXX")"          # a throwaway copy: the harness must never touch real saves
trap 'rm -rf "$scratch"' EXIT
[ -d "$work/userdata" ] && cp -a "$work/userdata/." "$scratch/"
MCX_BINARY="${MCX_BINARY:-mcx_harness}" MCX_USERDATA="$scratch" MCX_HARNESS="${1:-200}" bash "$root/tools/recomp/run_game.sh" "${2:-600}" 2>&1 | grep -a --line-buffered "harness:" | sed -u 's/^\[mcx\] harness: //'
exit "${PIPESTATUS[0]}"
