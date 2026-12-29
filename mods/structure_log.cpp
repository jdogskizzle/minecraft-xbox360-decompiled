// Writes down where the game places its structures, for testing world generation. MCX_MODS=structure_log
#include <mcx/sdk.h>

#include <iterator>

using namespace mcx;

static const Mod mod("structure_log", "logs every structure that is placed");

// remembers a structure for the maps that lead to it: the kind and the chunk it is in
static constexpr Function<0x827FE6C8, void(uint32_t settings, uint32_t kind, int32_t x, int32_t z)> rememberStructure{};

MCX_OVERRIDE(mod, 827FE6C8, rememberStructure, (uint32_t settings, uint32_t kind, int32_t x, int32_t z)) {
    static const char* const names[] = {"structure 0", "stronghold", "mineshaft", "village", "ravine", "structure 5", "End portal", "ocean monument", "End city", "woodland mansion", "buried treasure", "shipwreck"};
    mod.log("%s at chunk %d %d", kind < std::size(names) ? names[kind] : "unknown structure", x, z);
    rememberStructure.original(settings, kind, x, z);
}
