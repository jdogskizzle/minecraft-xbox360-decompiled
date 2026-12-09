# Host-independent build environment for the project's native tools.
FROM debian:trixie-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
        clang lld libclang-rt-19-dev gdb cmake ninja-build git ca-certificates python3 \
    && rm -rf /var/lib/apt/lists/*
