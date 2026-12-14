#!/usr/bin/env bash
# Installs the PC build as a Wolf app: builds the local/mcx image from the current runtime
# build ($MCX_WORK_DIR/recomp/mcx) and adds (or updates) a "Minecraft: Xbox 360 Edition" app
# in Wolf's config ($MCX_WOLF_CONFIG), in its last profile, with $MCX_WORK_DIR mounted at /mcx.
# The config belongs to root: it is edited through a container, after a backup next to it.
# Wolf reads its config when it starts: restart it afterwards.
set -euo pipefail
. "$(dirname "$0")/../lib/ghidra_env.sh"
: "${MCX_WOLF_CONFIG:?set MCX_WOLF_CONFIG in config.env to the path of the Wolf config.toml}"
work_abs="$(cd "$work" && pwd)"
bin="$work_abs/recomp/mcx"
[ -x "$bin" ] || { echo "build the runtime first (tools/recomp/build_runtime.sh)" >&2; exit 1; }
for d in base_files tu75_files; do
    [ -d "$work_abs/$d" ] || { echo "$work_abs/$d missing: run tools/recomp/run_game.sh once to unpack the game" >&2; exit 1; }
done

ctx="$(mktemp -d)"; trap 'rm -rf "$ctx"' EXIT
cp "$root/tools/wolf/Dockerfile" "$root/tools/wolf/startup-app.sh" "$bin" "$ctx/"
docker build -q -t local/mcx:latest "$ctx"

# the mods chosen in config.env (and their settings) become the app's environment
mod_env=""
[ -n "${MCX_MODS:-}" ] && mod_env+=", 'MCX_MODS=$MCX_MODS'"
for v in $(compgen -v MCX_MOD_); do mod_env+=", '$v=${!v}'"; done

app="$ctx/app.toml"
cat > "$app" <<TOML
    # mcx-app-begin (managed by minecraft_xbox360/tools/wolf/install.sh)
    [[profiles.apps]]
    icon_png_path = ''
    start_virtual_compositor = true
    title = 'Minecraft: Xbox 360 Edition'

        [profiles.apps.runner]
        base_create_json = '''{
  "HostConfig": {
    "IpcMode": "host",
    "CapAdd": ["SYS_ADMIN", "SYS_NICE", "SYS_PTRACE", "NET_RAW", "MKNOD", "NET_ADMIN"],
    "SecurityOpt": ["seccomp=unconfined", "apparmor=unconfined"],
    "Ulimits": [{"Name":"nofile", "Hard":524288, "Soft":524288}],
    "Privileged": false,
    "DeviceCgroupRules": ["c 13:* rmw", "c 239:* rmw"]
  }
}
'''
        devices = [ '/dev/uinput:/dev/uinput:rwm' ]
        env = [ 'RUN_SWAY=true', 'GOW_REQUIRED_DEVICES=/dev/uinput /dev/input/* /dev/dri/* /dev/nvidia*'$mod_env ]
        image = 'local/mcx:latest'
        mounts = [ '$work_abs:/mcx:rw' ]
        name = 'WolfMinecraftX360'
        ports = []
        type = 'docker'
    # mcx-app-end
TOML

cfg_dir="$(dirname "$MCX_WOLF_CONFIG")"; cfg_name="$(basename "$MCX_WOLF_CONFIG")"
docker run --rm -i -v "$cfg_dir:/cfg" -v "$app:/app.toml:ro" --entrypoint python3 local/mcx:latest - "/cfg/$cfg_name" <<'PY'
import re, shutil, sys, time
path = sys.argv[1]
text = open(path).read()
shutil.copy2(path, f'{path}.before-mcx-{time.strftime("%Y%m%d-%H%M%S")}')
block = open('/app.toml').read()
text = re.sub(r'\n?    # mcx-app-begin.*?# mcx-app-end\n', '\n', text, flags=re.S)
text = text.rstrip('\n') + '\n\n' + block
open(path, 'w').write(text)
print('Wolf config updated:', path)
PY
echo "Installed. Restart Wolf to load the app (docker restart wolf)."
