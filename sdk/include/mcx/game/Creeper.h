// Field names follow Java; offsets were read from the constructor and the save/load functions
// (keys "Fuse" and "ExplosionRadius").
#pragma once
#include <mcx/sdk.h>

// not in the symbol database: constructor names are recreated by the analysis
#define MCX_ADDR_Creeper_Creeper 822D8D18

namespace mcx::game {

struct Level;

struct Creeper {
    MCX_FIELD(int32_t, oldSwell, 0x748)
    MCX_FIELD(int32_t, swell, 0x74C)
    MCX_FIELD(int32_t, maxSwell, 0x750)              // fuse length in ticks
    MCX_FIELD(int32_t, explosionRadius, 0x754)
    MCX_FIELD(int32_t, droppedSkulls, 0x758)
};

inline constexpr Function<MCX_ADDRESS(MCX_ADDR_Creeper_Creeper), Creeper*(Creeper*, Level*)> Creeper_Creeper{};

} // namespace mcx::game
