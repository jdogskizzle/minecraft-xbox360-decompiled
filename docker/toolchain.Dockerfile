# Host-independent build environment for the project's native tools and the PC build.
# Graphics: Vulkan headers/loader, Mesa's software Vulkan driver (lavapipe) so the PC build can
# render headless in the container (screenshots for checking), glslang for shaders and SDL3
# for windows and input.
FROM debian:trixie-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
        clang lld libclang-rt-19-dev gdb cmake ninja-build git ca-certificates python3 \
        libvulkan-dev mesa-vulkan-drivers vulkan-tools glslang-tools libsdl3-dev \
    && rm -rf /var/lib/apt/lists/*
