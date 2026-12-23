#!/bin/bash
# Writes whole systems of the game as C++, one after the other, each as a commit of work/game (which is a local repository).
#   write_systems.sh BASE SYSTEM...      BASE: the commit or tag of work/game to start from. Everything after it is dropped!
# Systems: BlockEntity Item WorldGen World Storage Network Menus Rendering Rules
set -e
root=$(cd "$(dirname "$0")/../.." && pwd); game="$root/work/game"
[ $# -ge 2 ] || { sed -n 2,4p "$0"; exit 1; }
logs="$root/work/trace/write_systems"; mkdir -p "$logs/glue"
export MCX_GLUE_DIR="$logs/glue"          # the glue of the build is left alone
git -C "$game" reset -q --hard "$1"; git -C "$game" clean -fdq; shift
bind() { python3 -I "$root/tools/bind/bind.py" "$game" "$MCX_GLUE_DIR"; }
for system in "$@"; do
    echo "== $system"
    {
        bind
        python3 "$root/tools/rewrite/write_family.py" "$system" --write
        for _ in 1 2; do python3 -I "$root/tools/rewrite/tidy.py"; done
        bind
        python3 "$root/tools/rewrite/check_arguments.py"
    } > "$logs/$system.txt" 2>&1
    grep -E 'methods written|Error|error:|leave out' "$logs/$system.txt" | cut -c1-200
    git -C "$game" add -A
    git -C "$game" commit -qm "$system: every class, written from the game's code (not tested yet)"
done
