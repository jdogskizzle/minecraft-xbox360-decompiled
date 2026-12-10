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
| VMX128 support | `tools/vmx128/` | Ghidra's PowerPC language lacks the Xbox 360's VMX128 vector instructions, so disassembly stopped at every one. `gen_vmx128_sinc.py` generates SLEIGH for all 90 (128 vector registers, exact aligned loads/stores, named p-code ops for the rest) from the binutils-derived opcode table fetched with XenonRecomp; `install.sh` adds it to the local Ghidra (run by `setup_ghidra.sh`). Generated files stay in `third_party/` |
| Analyse | Ghidra + XEXLoaderWV | Auto-analysis, kernel/XAM import naming, RTTI labelling (`EnableXexAnalyzers.java` turns the RTTI analyzer on) |
| Recover classes | `tools/ghidra_scripts/RecoverRttiClasses.java` | One Ghidra class per RTTI type (namespaced, with base classes), labelled vtables, virtual functions moved into the most-base class that holds them as `vfunc_<slot>`; writes `work/rtti_classes.tsv`. Classes in anonymous namespaces or local to a function go under `local_classes::` |
| Name constructors/destructors | `tools/ghidra_scripts/RecoverCtorsDtors.java` | Finds functions that build a vtable address (lis + addi/subi/ori) and classifies them as constructors, destructors and virtual (deleting) destructors per class |
| Name runtime helpers | `tools/ghidra_scripts/NameRuntimeHelpers.java` | Recognises the MSVC prologue/epilogue chains by pattern and names every entry `__savegprlr_N`, `__restgprlr_N`, `__savefpr_N`, `__restfpr_N` |
| Apply hand-made names | `tools/ghidra_scripts/ImportSymbols.java` | Applies `symbols/tu75.tsv` last, so our names and signatures win over generated ones |

Current result for TU75: 43,490 functions, 3,439 classes, 3,701 vtables, 16,536 virtual
functions attributed to their class (244 left unassigned because the linker folded identical
code across unrelated classes), 4,152 constructors, 283 destructors and 586 virtual
destructors. Every instruction decodes; the only unresolved words are import records
inside the kernel/XAM import stubs.

Verified build: title `584111F7`, XEX version `0.0.80.1`, image `0x82000000`–`0x84720000`,
entry point `0x82B5FB50`.

## Decompiled output

`tools/decompile_all.sh` decompiles every function with Ghidra's parallel decompiler into
`work/decomp/` (one `.c` file per class or namespace under `classes/`, global functions by
64 KB page under `global/`, plus `failures.tsv` and `summary.txt`). `tools/decompile_all.sh
retry [seconds]` retries only the failures with a longer limit. Functions that crash the
native decompiler are retried automatically with unreachable-code elimination off (needed for
one TU75 function). Current result: all 43,285 functions decompiled (the remaining 205
entries in the program are external imports and one-instruction jump stubs) in about nine
minutes, 54 MB of C in 3,515 files. This output is the game's
code: it stays in the git-ignored `work/` folder and is never committed or pushed. Rerun it
after the symbol database grows to get the improved names.

## Symbol database

`symbols/tu75.tsv` is the tracked record of the decompilation: one line per function or
label we have identified (address, kind, `Namespace::name`, optional C signature, note,
optional flags such as `noreturn`, which also repairs the false fall-through after calls). It
holds names only, never game code. Workflow: name things in the Ghidra GUI, close it, run
`tools/export_symbols.sh`, review `git diff symbols/` and commit. Generated names
(`vfunc_N`, constructors, destructors) are not stored there; the pipeline recreates them.

## Roadmap

1. **Map the binary** (current): name classes from RTTI, locate core systems (blocks/tiles,
   items, entities, world gen, chunk storage & save format, networking, UI, rendering).
   Keep names/types in a tracked, game-free form (symbol map, headers we write ourselves).
2. **Choose a build strategy** for running modified code on hardware: hook-and-extend
   (keep the original binary, inject our compiled code) versus progressive decompilation
   into rebuildable source. See *Open questions*.
3. **Java 1.14 "Village & Pillage"**, then each following release in order.

## PS4 Edition reference

The PS4 Edition (`CUSA00744`) kept receiving updates after the Xbox 360 stopped. Its final
patch (app version 03.53, i.e. 1.95) goes in `$MCX_PS4_DIR`. The executable inside is in the
package's encrypted filesystem image, which only the console decrypts: install the patch on
a jailbroken PS4 and dump the decrypted `eboot.bin` into `$MCX_PS4_DIR`. It is then loaded
as a second program in the Ghidra project, as an x86-64 reference for matching and naming
TU75 functions.

## Open questions

- Toolchain for code that runs on the console (PowerPC Xenon, XEX format, signing).
  Running unsigned/modified code on real hardware requires an RGH/JTAG console.
- Emulator for testing: Xenia Canary.
