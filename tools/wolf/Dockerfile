# The PC build of Minecraft: Xbox 360 Edition as a Wolf (Games on Whales) app: Wolf's base app
# image (Sway, GPU, input, audio) plus SDL3, the Vulkan loader and the runtime binary. The
# game's files are not in the image: they are mounted from your work directory at /mcx.
FROM ghcr.io/games-on-whales/base-app:edge
RUN apt-get update && apt-get install -y --no-install-recommends libsdl3-0 libvulkan1 && \
    rm -rf /var/lib/apt/lists/*
COPY --chmod=755 mcx /opt/mcx/mcx
COPY --chmod=755 startup-app.sh /opt/gow/startup-app.sh
