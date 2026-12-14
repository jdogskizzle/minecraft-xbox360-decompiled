#pragma once
#include <mcx/game/String.h>
#include <mcx/gen/registries.h>     // game::Blocks: every block, by its registry name

namespace mcx::game {

struct Block {
    static constexpr float UNBREAKABLE = 3.40282346638528859812e38f;   // destroy time of bedrock
    MCX_FIELD(float, destroyTime, 0x40)              // Java: hardness
    MCX_FIELD(float, explosionResistance, 0x44)

    static inline constexpr Function<MCX_ADDRESS(MCX_ADDR_Block_getId), int(Block*)> getId{};
    // also raises explosionResistance to five times the value
    static inline constexpr Function<MCX_ADDRESS(MCX_ADDR_Block_setDestroyTime), void(Block*, float)> setDestroyTime{};
    static inline constexpr Function<MCX_ADDRESS(MCX_ADDR_Blocks_getRegisteredBlock), Block*(WString*)> byName{};
};

} // namespace mcx::game
