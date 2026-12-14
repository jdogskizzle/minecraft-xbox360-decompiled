# Minecraft: Xbox 360 Edition — decompilation

Tooling to decompile the final Xbox 360 Edition release (Title Update 75), with the aim of
extending the game and bringing it forward one Java Edition release at a time (1.14, 1.14.1,
…), targeting real Xbox 360 hardware and the Xenia emulator.

This repository contains tools, a PC runtime, a modding SDK and symbol names only. It contains no game code
or assets: everything derived from the game is generated locally from a user-supplied copy
into the git-ignored `work/` folder. Assets needed for later Java versions are downloaded
from official sources at build time rather than stored in the repository.

## Requirements

- A copy of Minecraft: Xbox 360 Edition (title ID `584111F7`, the arcade package) and its
  Title Update 75 package
- Linux with Python 3.10+, Docker (for the Clang toolchain container), curl and unzip

Machine-specific settings go in `config.env` (copy `config.example.env`); scripts stop with a
clear message if a required value is missing. These include the resource limits for headless
Ghidra, `MCX_GHIDRA_MAXMEM` (Java heap) and `MCX_GHIDRA_THREADS` (worker threads, and so the
number of parallel native decompiler processes), applied by `tools/lib/ghidra_env.sh`. Third-party tools are downloaded into the
git-ignored `third_party/` folder by the setup scripts.

## Quick start

```sh
cp config.example.env config.env   # set the paths to the game package and title update
tools/build_xex.sh                 # -> work/default_tu75.xex (+ .exe PE image)
tools/setup_ghidra.sh              # JDK 25 + Ghidra 12.2 + XEXLoaderWV + VMX128 support
tools/ghidra_analyze.sh            # headless import, analysis and naming -> work/ghidra/
tools/decompile_all.sh             # C for every function -> work/decomp/
third_party/ghidra/ghidraRun       # open work/ghidra/MinecraftX360.gpr interactively
```

## Pipeline

| Step | Tool | Notes |
|------|------|-------|
| Extract `default.xex` from the arcade package (`000D0000`) and `default.xexp` from the TU package | `tools/stfs.py` | STFS reader; every block is SHA-1 checked against the package hash tables |
| Apply the TU delta patch, decrypt, decompress | `tools/xexpatch` | CLI over XenonRecomp's `XexPatcher`, with fixes in `xex_patcher-fixes.patch` (buffer sizing when the base image is larger than the patched one; overlapping copies) |
| Verify | `tools/xexinfo.py` | Walks the page-descriptor SHA-1 chain anchored in the signed header: a pass means the image is byte-identical to the signed TU75 executable |
| VMX128 support | `tools/vmx128/` | Ghidra's PowerPC language lacks the Xbox 360's VMX128 vector instructions, so disassembly stopped at every one. `gen_vmx128_sinc.py` generates SLEIGH for all 90 (128 vector registers, exact aligned loads/stores, named p-code ops for the rest) from the binutils-derived opcode table fetched with XenonRecomp; `install.sh` adds it to the local Ghidra (run by `setup_ghidra.sh`). Generated files stay in `third_party/` |
| Analyse | Ghidra + XEXLoaderWV | Auto-analysis, kernel/XAM import naming, RTTI labelling (`EnableXexAnalyzers.java` turns the RTTI analyzer on) |
| Recover classes | `tools/ghidra_scripts/RecoverRttiClasses.java` | One Ghidra class per RTTI type (namespaced, with base classes), labelled vtables, virtual functions moved into the most-base class that holds them as `vfunc_<slot>`; writes `work/rtti_classes.tsv`. Classes in anonymous namespaces or local to a function go under `local_classes::` |
| Name constructors/destructors | `tools/ghidra_scripts/RecoverCtorsDtors.java` | Finds functions that build a vtable address (lis + addi/subi/ori) and classifies them as constructors, destructors and virtual (deleting) destructors per class; a function writing unrelated classes' vtables (a helper object built inline) goes to the class with the deepest hierarchy; exception classes (inlined throw paths) never own a function that writes another class's vtable, and own an exception-only writer only if it is at most 96 bytes |
| Name runtime helpers | `tools/ghidra_scripts/NameRuntimeHelpers.java` | Recognises the MSVC prologue/epilogue chains by pattern and names every entry `__savegprlr_N`, `__restgprlr_N`, `__savefpr_N`, `__restfpr_N` |
| Name virtual slots | `tools/ghidra_scripts/ApplyVslotNames.java` | Applies `symbols/tu75_vslots.tsv`: a name for a base class's vtable slot renames that slot in the class and every override |
| Name fields | `tools/analysis/field_names.py`, `tools/ghidra_scripts/ApplyFieldNames.java` | Members written under a save-data key, or loaded from one, take the key's name (`symbols/tu75_fields.tsv`, rerun the script after names change), applied to the class and its subclasses: 123 names from 54 classes, 406 fields in the class structures |
| Name by reading (pilot: `Entity` family) | `tools/trace/`, `tools/java/{facts,match}.py`, `tools/naming/` | Run-time tracing (`MCX_TRACE_BUILD=1 tools/recomp/build_runtime.sh`, then play with `MCX_BINARY=mcx_trace`) places loose functions in classes; a matcher pairs virtual slots with Java methods by what they refer to and which classes override them; language-model readers name the rest from the code, and `apply.py` records high and medium confidence names with how each was found |
| Apply symbol database | `tools/ghidra_scripts/ImportSymbols.java` | Applies `symbols/tu75.tsv`, so hand-identified names and signatures take precedence over generated ones |
| Class and vtable types | `tools/ghidra_scripts/BuildClassTypes.java` | A `<Class>_vtbl` structure per class with a field per slot named after its function, a `vtbl` pointer at offset 0 of each class structure, and the `__thiscall` convention on methods with default signatures so `this` is typed (needs the prototype added by `tools/cspec/add_thiscall.py`, run by `setup_ghidra.sh`) |
| Class layouts | `tools/ghidra_scripts/BuildClassLayouts.java` | Decompiles every method and records the offsets and sizes it accesses through `this` (Ghidra's FillOutStructureHelper); each class structure gets the majority-size field at each offset, including the observations of its offset-0 bases. On TU75: 46,762 fields in 3,124 classes, and raw `(this + 0x…)` accesses in the decompiled output drop from 12,456 to 30 |

Current result for TU75: 43,490 functions, 3,439 classes, 3,701 vtables, 16,536 virtual
functions attributed to their class (244 left unassigned because the linker folded identical
code across unrelated classes), 4,140 constructors, 286 destructors and 587 virtual
destructors. Every instruction decodes; the only unresolved words are import records
inside the kernel/XAM import stubs.

Verified build: title `584111F7`, XEX version `0.0.80.1`, image `0x82000000`–`0x84720000`,
entry point `0x82B5FB50`.

## Decompiled output

`tools/decompile_all.sh` decompiles every function with Ghidra's parallel decompiler into
`work/decomp/`: one `.c` file per class or namespace under `classes/`, global functions by
64 KB page under `global/`, plus `failures.tsv` and `summary.txt`. `tools/decompile_all.sh
retry [seconds]` retries only the failures with a longer limit. Functions that crash the
native decompiler are retried automatically with unreachable-code elimination off (needed for
one TU75 function).

Current result: all 43,285 functions decompiled (the remaining 205 entries in the program are
external imports and one-instruction jump stubs), about 54 MB of C in 3,515 files, in roughly
nine minutes. The output is generated locally and is never committed to this repository.
After each full run it is snapshotted into a separate local git repository in
`work/decomp/.git` (no remote; the script refuses to snapshot if one is added), so
`git -C work/decomp log -p` shows how the decompilation changes as names and types are
added. Set `MCX_DECOMP_HISTORY=0` to skip snapshots. Rerun after the symbol database
changes to pick up new names.

## Base game

The original base-game executable (2012, version 0.0.0.1) can be analysed and decompiled
with the same pipeline by setting `MCX_TARGET=base`: the loader decrypts the arcade
package's `default.xex` directly, and it gets its own Ghidra project (`work/ghidra_base`)
and output folder (`work/decomp_base`, with its own local snapshot history). The symbol
database is not applied there, since its addresses and slots are for TU75.

```sh
MCX_TARGET=base tools/ghidra_analyze.sh
MCX_TARGET=base tools/decompile_all.sh
```

Current result: 33,036 functions, 683 classes with vtables, 989 constructors and 4,681
fields recovered; all 33,056 functions decompiled. One function (`827271D8`) ends in a
computed jump into its own code that the decompiler cannot bound; `symbols/base_jumptables.tsv`
gives it the candidate targets (applied by `ApplyJumpTables.java`; approximate, so its switch may
show extra cases).

## Symbol database

The decompilation's progress is recorded in two tracked files, which hold names only:

- `symbols/tu75.tsv`: one line per identified function or label (address, kind,
  `Namespace::name`, optional C signature, note, optional flags: `noreturn`, which
  also repairs the false fall-through after calls to that function, and `static`, which keeps
  a static member function from being given a `this` parameter).
- `symbols/tu75_vslots.tsv`: names for virtual-function slots of base classes, applied to
  the whole hierarchy. A slot is `N` in the primary vtable or `offXX:N` in a secondary
  (interface) vtable at offset `XX`.

To contribute names: rename things in the Ghidra GUI, close it, run
`tools/export_symbols.sh`, review `git diff symbols/` and commit. Generated names
(`vfunc_N`, constructors, destructors, runtime helpers) are not stored; the pipeline
recreates them.

## Naming workflow

1. Find candidates with the analysis tools (they read the local `work/` output and print short
   summaries):
   - `tools/analysis/slot_profile.py BASE [SLOT ...]`: per-slot implementations, length,
     signatures, constant and string returns for a class family's unnamed slots
   - `tools/analysis/load_trace.py [FUNCTION ...]`: key read -> setter slot pairs across the
     load routines
   - `tools/analysis/holder_map.py ADDRESS PREFIX`: label rows for a function that stores
     registered objects in globals by name
   - `tools/java/fetch.sh` + `tools/java/align.py`: Java Edition's official names and
     declaration order (client jar + Mojang mappings, downloaded to `third_party/java/`, read
     only for names). Between two named slots whose distance matches Java's, the slots in
     between get Java's names; only runs whose members all agree with their bodies are kept.
2. Collect a batch of confirmed names in `symbols/tu75.tsv` / `symbols/tu75_vslots.tsv`.
3. Apply them with `tools/apply_names.sh` (about 15 seconds, no re-import); a full
   `tools/ghidra_analyze.sh` is only needed when the analysis scripts change.
4. Commit the batch; re-run `tools/decompile_all.sh` when the next analysis needs fresh output.

## Roadmap

1. **Map the binary** (in progress): name classes, methods and data, and locate the core
   systems (blocks, items, entities, world generation, chunk storage and save format,
   networking, UI, rendering).
2. **Build strategy** for running modified code on hardware: hook-and-extend (keep the
   original binary and inject compiled code, shipped as a title update patch) versus
   progressive decompilation into rebuildable source.
3. **Java 1.14 "Village & Pillage"**, then each following release in order.

## Native PC build (in progress)

A second target, alongside the console: the executable statically recompiled to x86-64 C++
with [XenonRecomp](https://github.com/hedge-dev/XenonRecomp), running on a PC runtime
(`runtime/`) that implements the console's kernel and system calls. Everything derived from
the game is generated locally from your own packages into `$MCX_WORK_DIR`; nothing of it is
committed.

| Step | Command | Notes |
|---|---|---|
| Build the recompiler | `tools/recomp/build.sh` | applies `tools/recomp/xenonrecomp-instructions.patch`: 33 instructions this game uses that upstream lacks, non-trapping divides, counter branches into neighbouring functions as tail calls, conditional returns (`bdzlr`) no longer ending a function, `mftb` on a 50 MHz guest timebase |
| Recompile | `tools/recomp/run.sh` | 267 jump tables found by `switch_tables.py` (XenonAnalyse's patterns match none of this game's), explicit bounds for switch functions without `.pdata` |
| Build the PC executable | `tools/recomp/build_runtime.sh` | the runtime plus weak stubs for imports it does not implement yet (each logs its first call); `imports.txt` lists all 271 |
| Run | `tools/recomp/run_game.sh [seconds]` | unpacks the base game and title update files on first use; `MCX_SELFTEST=1` checks recompiled library routines, `MCX_TRACE_FS=1` logs file access |

The PC build plays: menus, creating, saving and loading worlds, mini game lobbies, keyboard
and controller, and sound. Graphics replace the game's render layer (4J's `Renderer`) on
Vulkan (`runtime/render4j.cpp`). `tools/wolf/install.sh` installs it as a Wolf
(Games on Whales) app. Not done yet: mipmaps, save thumbnails, online features.

## Mods and the SDK

New features are ordinary C++ in `mods/`, written against the typed game objects in `sdk/`
without touching generated code. See [sdk/README.md](sdk/README.md).

## PS4 Edition reference

The PS4 Edition (`CUSA00744`) received updates after the Xbox 360 Edition stopped. Its final
patch (app version 03.53, game version 1.95) can serve as an x86-64 reference for matching
and naming TU75 functions. The executable is inside the package's encrypted filesystem image,
which only the console decrypts: install the patch on a jailbroken PS4, dump the decrypted
`eboot.bin` into `$MCX_PS4_DIR`, and load it as a second program in the Ghidra project.

## Notes

- Running modified code on real hardware requires an RGH/JTAG console.
- Xenia Canary is the intended emulator for testing.
