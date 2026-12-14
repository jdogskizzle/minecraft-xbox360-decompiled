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

## Console

Only the PC implementation of `mcx/sdk.h` exists. The console target will need its own,
over native code, with the same names, plus a way to build and patch code into a title
update; `mods/` is meant to compile unchanged against it.
