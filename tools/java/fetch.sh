#!/usr/bin/env bash
# Downloads a Java Edition client jar and Mojang's official mappings into third_party/java/
# (git-ignored), from Mojang's version manifest, as the launcher does. Used only to read class
# and method names and their declaration order for aligning with the console edition.
#   tools/java/fetch.sh [VERSION]   (default 1.14.4, the first release with official mappings)
set -euo pipefail
root="$(cd "$(dirname "$0")/../.." && pwd)"
ver="${1:-1.14.4}"
out="$root/third_party/java/$ver"
mkdir -p "$out"
manifest=https://piston-meta.mojang.com/mc/game/version_manifest_v2.json
vurl=$(curl -fsSL "$manifest" | python3 -I -c "import json,sys; v=sys.argv[1]; print(next(x['url'] for x in json.load(sys.stdin)['versions'] if x['id']==v))" "$ver")
curl -fsSL "$vurl" -o "$out/version.json"
read -r jar maps < <(python3 -I -c "import json,sys; d=json.load(open(sys.argv[1]))['downloads']; print(d['client']['url'], d['client_mappings']['url'])" "$out/version.json")
curl -fsSL "$jar" -o "$out/client.jar"
curl -fsSL "$maps" -o "$out/client.txt"
ls -la "$out"
