// Every breakable block breaks faster. MCX_MODS=soft_blocks, MCX_MOD_SOFT_BLOCKS_FACTOR
// (fraction of the normal breaking time, default 0.2).
#include <mcx/game/Block.h>

using namespace mcx;

static const Mod mod("soft_blocks", "blocks break faster");

static const OnBlocksReady soften{mod, [] {
    float factor = float(mod.option("factor", 0.2));
    int changed = 0;
    for (auto& entry : game::Blocks::all) {
        game::Block* block = reinterpret_cast<game::Block*>(entry.get());
        float time = block ? float(block->destroyTime()) : 0;
        if (time <= 0 || time >= game::Block::UNBREAKABLE) continue;   // air, instant and unbreakable
        block->destroyTime() *= factor;
        changed++;
    }
    mod.log("%d blocks, breaking time x%g", changed, double(factor));
}};
