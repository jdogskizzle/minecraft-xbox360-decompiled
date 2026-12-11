#!/bin/bash
# Wolf app entry: runs the PC build windowed inside Wolf's Sway session.
set -e
source /opt/gow/bash-lib/utils.sh
source /opt/gow/launch-comp.sh
export MCX_WINDOW=1 SDL_VIDEO_DRIVER=wayland
mkdir -p /mcx/userdata /mcx/logs
cd /opt/mcx
# the session's log is kept in the work directory (logs/), as the container is removed after it
log="/mcx/logs/session-$(date +%Y%m%d-%H%M%S).log"
exec > >(tee -a "$log") 2>&1
gow_log "Minecraft: Xbox 360 Edition (PC build)"
launcher /opt/mcx/mcx /mcx/default_tu75.xex /mcx/base_files /mcx/tu75_files /mcx/userdata
