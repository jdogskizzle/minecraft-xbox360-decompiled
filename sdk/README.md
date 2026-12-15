# Modding SDK

Write features as normal C++ against the game's objects. Everything here is our own code plus
names, addresses and field offsets; no game code.

```cpp
#include <mcx/game/Block.h>
using namespace mcx;

static const Mod mod("soft_dirt", "dirt breaks at once");

static const OnBlocksReady change{mod, [] {
    game::Blocks::dirt->destroyTime() = 0;
}};
```

Put the file in `mods/`, run `tools/recomp/build_runtime.sh`, and enable it with
`MCX_MODS=soft_dirt` (in `config.env` for the Wolf app, then `tools/wolf/install.sh`).

## What you can use

| | |
|---|---|
| Game functions | `game::Block::getId(block)`; `f.original(...)` calls the game's own version |
| Replacing a function | `MCX_OVERRIDE(mod, MCX_ADDR_..., function, (arguments)) { ... }`, see `mods/creeper_tweaks.cpp`. One override per game function |
| Fields | `creeper->maxSwell() = 60` |
| Registries | `game::Blocks::stone`, `game::Blocks::all` (also `Items`, `SoundEvents`, `Enchantments`, `MobEffects`, `Potions`) |
| Strings for the game | `game::TempString name("stone"); game::Block::byName(name.get())` |
| Virtual calls | `vcall<R>(object, slot, args...)`, slots from `symbols/tu75_vslots.tsv` |
| Events | `OnBlocksReady` |
| Settings | `mod.option("radius", 6)` reads `MCX_MOD_<NAME>_RADIUS` |

Game functions can only be called from inside an override or an event, on the game's thread.

## Describing more of the game

1. Name the function or global in `symbols/tu75.tsv`. `tools/sdk/gen.py` turns every entry
   into `MCX_ADDR_<Class>_<name>` at build time.
2. Declare its signature and the fields you need in `include/mcx/game/<Class>.h`, with
   `MCX_FIELD(type, name, offset)` and `Function<address, signature>`.
3. Add a check to `mods/sdk_selftest.cpp` and run it with `MCX_MODS=sdk_selftest`: a wrong
   signature or offset otherwise corrupts the game quietly.

Calling convention (from the binary): every argument uses one integer register slot, and
floating-point arguments travel in `f1`, `f2`, ... leaving their slot unused. More than eight
arguments and returning structures by value are not supported yet.

## Testing rewritten source against the game

`tools/recomp/run_harness.sh` runs the game's original code and each rewritten method on identical,
artificial objects (random field values, a fake level, the game's own synched-value item objects) and
compares the return value and every byte either one wrote. It needs no world and no window.
Each method's runs happen in a forked copy of the process, because the game's code may write through
garbage pointers; a crash or hang there costs one run.

Each method runs twice per round: once with the game's own callees running for real, and once with
every call out of the method mocked. A mocked call is recorded (target address and arguments) and
answered with a canned value that is the same for the game's code and the rewrite, so the two are
compared on which functions they call, in which order and with which arguments, as well as on the
memory they write and what they return. Mocking is what makes parent-class calls such as
`Monster::tick()` testable on an artificial object. Rewritten methods run for real even then (they
are tested on their own, and the game's code would otherwise record a call the rewrite does inline).
Mocking needs the harness build: `MCX_HARNESS_BUILD=1 tools/recomp/build_runtime.sh` (about 6
minutes; it recompiles the game with a hook at every function entry). Without it only the real
pass runs.

A method ends up identical, different (the first difference is named: `object +0x74C`,
`synched value +0x15C`, `call 2 to 0x8234C038, float argument 2: 0.5 in the game, 0.6 in the
rewrite`, a return value), or "could not run" (the game's code faults even on a mocked object).
Heap pointers compare by block size, since two allocations cannot share an address.

Pointer arguments (a save tag, say) are artificial objects, and such methods run in the mocked pass
only. Text is compared by content: however the compiler built a string from characters (the
constructor, or `wcslen` and `assign` inline) it counts as one event, "a string made from this text",
so a misspelt key in a save method is caught. Freeing a string is ignored. Arguments are compared at the
width the rewrite passes (a byte is a byte), and callees answer 0, 1 or an object pointer, because the
harness cannot know a callee's return type and the game never sees a `bool` as anything else.
Synched values marked `(byte flag)` in the symbol file only ever hold 0 or 1 in the fixtures.

An identical result over random inputs is stronger than a play test (it reaches values a game never
produces), but it is not a proof, and it says nothing about methods that need a world.

## Console

Only the PC implementation of `mcx/sdk.h` exists. The console target will need its own,
over native code, with the same names, plus a way to build and patch code into a title
update; `mods/` is meant to compile unchanged against it.
