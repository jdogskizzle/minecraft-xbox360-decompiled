#!/usr/bin/env bash
# Runs the PC build (tools/recomp/build_runtime.sh) on TU75 in the toolchain container, under
# the CPU/memory caps and a time limit. The game's files are unpacked on first use from your
# packages: the base game (arcade package) into $MCX_WORK_DIR/base_files and the title update
# into $MCX_WORK_DIR/tu75_files; $MCX_WORK_DIR/userdata is the writable user directory.
# usage: run_game.sh [seconds (default 60)]
set -euo pipefail
. "$(dirname "$0")/../lib/ghidra_env.sh"
: "${MCX_GAME_DIR:?set MCX_GAME_DIR in config.env}"
: "${MCX_TU_PACKAGE:?set MCX_TU_PACKAGE in config.env}"
out="$work/recomp"
if [ ! -d "$work/base_files" ]; then
    pkgs=("$MCX_GAME_DIR"/Content/0000000000000000/584111F7/000D0000/*)
    [ ${#pkgs[@]} -eq 1 ] || { echo "expected one game package in $MCX_GAME_DIR/Content/.../584111F7/000D0000" >&2; exit 1; }
    python3 -I "$root/tools/stfs.py" extract "${pkgs[0]}" "$work/base_files" > /dev/null
fi
if [ ! -d "$work/tu75_files" ]; then
    python3 -I "$root/tools/stfs.py" extract "$MCX_TU_PACKAGE" "$work/tu75_files" > /dev/null
    rm -f "$work/tu75_files/default.xexp"
fi
# MCX_USERDATA: another writable user directory (test runs that should not touch saves)
userdata="${MCX_USERDATA:-$work/userdata}"
mkdir -p "$userdata"
gpu=()
# MCX_USE_GPU=1 (config.env): the NVIDIA GPU through the container toolkit, else software Vulkan
# MCX_NO_GPU=1: this run draws in software, whatever config.env says (the harness needs no graphics card)
[ -n "${MCX_USE_GPU:-}" ] && [ -z "${MCX_NO_GPU:-}" ] && gpu=(--gpus all -e NVIDIA_DRIVER_CAPABILITIES=all)
run_guarded "docker kill mcx-run-$$" docker run --rm --name "mcx-run-$$" "${gpu[@]}" --cpus="$(( ${MCX_CPU_QUOTA%\%} / 100 ))" --memory="$MCX_MEMORY_MAX" -u "$(id -u):$(id -g)" \
    -v "$work:$work" -e MCX_TRACE_FS -e MCX_TRACE_CONTENT -e MCX_SELFTEST -e SDL_AUDIO_DRIVER -e SDL_AUDIO_DISK_OUTPUT_FILE -e MCX_TRACE_MEM -e MCX_TRACE_RENDER -e MCX_SCREENSHOT -e MCX_TRACE_DRAWS -e MCX_TRACE_FROM -e MCX_AUTO_INPUT -e MCX_TRACE_THREADS -e MCX_UNCAPPED -e MCX_PROFILE_NAME -e MCX_MODS -e MCX_HARNESS -e MCX_HARNESS_SEED -e MCX_HARNESS_WATCH -e MCX_HARNESS_FOLLOW -e MCX_HARNESS_ATTEMPT -e MCX_HARNESS_EXACT -e MCX_HARNESS_CALLS -e MCX_HARNESS_ONES -e MCX_HARNESS_ALL -e MCX_HARNESS_ONLY -e MCX_HARNESS_VERBOSE -e MCX_HARNESS_DEBUG -e MCX_HARNESS_TRACE -e MCX_HARNESS_MOCKS -e MCX_HARNESS_NEUTRAL -e MCX_HARNESS_REACH -e MCX_HARNESS_HANG -e MCX_TRACE_VTABLES -e MCX_TRACE_OUT $(env | sed -n 's/^\(MCX_MOD_[A-Z0-9_]*\)=.*/-e \1/p') -e MCX_SCREENSHOT_EVERY -e MCX_FATAL_MEMORY -e MCX_HEAP_CHECK -e MCX_HEAP_CHECK_MEGABYTES -e MCX_HEAP_CHECK_MAKERS -e MCX_HEAP_CHECK_RELEASERS -w "$out" mcx-toolchain \
    timeout --signal=INT "${1:-60}" "./${MCX_BINARY:-mcx}" "$work/default_tu75.xex" "$work/base_files" "$work/tu75_files" "$userdata"
