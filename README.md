# Minecraft: Xbox 360 Edition — reverse engineering & update project

Goal: understand the final Xbox 360 Edition build (TU75) well enough to extend it, then
bring it forward one Java Edition release at a time (1.14, 1.14.1, …), running on real
Xbox 360 hardware with an emulator for fast iteration.

## Ground rules

- **No game code or assets in the repo.** Everything derived from the game (extracted
  packages, decrypted binaries, Ghidra projects, exports) lives in the git-ignored `work/`
  folder and is regenerated from your own dump. New assets needed for later Java
  versions are downloaded from official sources at build time, never committed.
- Machine-specific paths live in `config.env` (copy `config.example.env`); scripts fail
  clearly if a value is missing.
- Third-party tools are fetched into the git-ignored `third_party/` by setup scripts.

## Setup

Requirements: Python 3.10+, Docker (for the Clang toolchain container), curl, unzip.

```sh
cp config.example.env config.env   # fill in paths to your game dump and title update
tools/build_xex.sh                 # -> work/default_tu75.xex (+ .exe PE image)
tools/setup_ghidra.sh              # JDK 25 + Ghidra 12.2 + XEXLoaderWV into third_party/
tools/ghidra_analyze.sh            # headless import + auto-analysis -> work/ghidra/
third_party/ghidra/ghidraRun       # open work/ghidra/MinecraftX360.gpr
```

## Pipeline

| Step | Tool | Notes |
|------|------|-------|
| Extract `default.xex` from the arcade package (`000D0000`) and `default.xexp` from the TU package | `tools/stfs.py` | STFS reader; every block is SHA-1 checked against the package hash tables |
| Apply the TU delta patch, decrypt, decompress | `tools/xexpatch` | CLI over XenonRecomp's `XexPatcher`, with local fixes in `xex_patcher-fixes.patch` (buffer sizing when the base image is larger than the patched one; overlapping copies) |
| Verify | `tools/xexinfo.py` | Walks the page-descriptor SHA-1 chain anchored in the signed header: a pass means the image is byte-identical to the signed TU75 executable |
| Analyse | Ghidra + XEXLoaderWV | Kernel/XAM import naming, MSVC RTTI class recovery |

Verified build: title `584111F7`, XEX version `0.0.80.1`, image `0x82000000`–`0x84720000`,
entry point `0x82B5FB50`.

## Roadmap

1. **Map the binary** (current): name classes from RTTI, locate core systems (blocks/tiles,
   items, entities, world gen, chunk storage & save format, networking, UI, rendering).
   Keep names/types in a tracked, game-free form (symbol map, headers we write ourselves).
2. **Choose a build strategy** for running modified code on hardware: hook-and-extend
   (keep the original binary, inject our compiled code) versus progressive decompilation
   into rebuildable source. See *Open questions*.
3. **Java 1.14 "Village & Pillage"**, then each following release in order.

## Open questions

- Toolchain for code that runs on the console (PowerPC Xenon, XEX format, signing).
  Running unsigned/modified code on real hardware requires an RGH/JTAG console.
- Emulator for testing: Xenia Canary.
