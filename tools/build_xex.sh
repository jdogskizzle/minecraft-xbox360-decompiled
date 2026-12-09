#!/usr/bin/env bash
# Produces $MCX_WORK_DIR/default_tu75.xex: the base game XEX with the title update
# applied, decrypted and decompressed, verified against the signed page hashes.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
[ -f "$root/config.env" ] && { set -a; . "$root/config.env"; set +a; }
: "${MCX_GAME_DIR:?set MCX_GAME_DIR (see config.example.env)}"
: "${MCX_TU_PACKAGE:?set MCX_TU_PACKAGE (see config.example.env)}"
: "${MCX_WORK_DIR:?set MCX_WORK_DIR (see config.example.env)}"
work="$(cd "$root" && realpath -m "$MCX_WORK_DIR")"
out_name="${MCX_OUT_NAME:-default_tu75}"

# 584111F7 = Minecraft: Xbox 360 Edition; 000D0000 = arcade title package
shopt -s nullglob
pkgs=("$MCX_GAME_DIR"/Content/0000000000000000/584111F7/000D0000/*)
[ ${#pkgs[@]} -eq 1 ] || { echo "expected one game package in $MCX_GAME_DIR/Content/.../584111F7/000D0000" >&2; exit 1; }

docker_run() {
    docker run --rm -u "$(id -u):$(id -g)" -v "$root:$root" -v "$work:$work" -w "$root" mcx-toolchain "$@"
}
docker image inspect mcx-toolchain >/dev/null 2>&1 || docker build -t mcx-toolchain -f "$root/docker/toolchain.Dockerfile" "$root/docker"
[ -x "$root/tools/xexpatch/xexpatch" ] || docker_run tools/xexpatch/build.sh

mkdir -p "$work/base" "$work/tu"
python3 -I "$root/tools/stfs.py" extract "${pkgs[0]}" "$work/base" default.xex
python3 -I "$root/tools/stfs.py" extract "$MCX_TU_PACKAGE" "$work/tu" default.xexp
docker_run tools/xexpatch/xexpatch "$work/base/default.xex" "$work/tu/default.xexp" "$work/$out_name.xex"
python3 -I "$root/tools/xexinfo.py" "$work/$out_name.xex" --extract-pe "$work/$out_name.exe"
