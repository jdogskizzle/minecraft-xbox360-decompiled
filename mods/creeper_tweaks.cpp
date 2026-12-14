// Changes how new creepers explode. MCX_MODS=creeper_tweaks, MCX_MOD_CREEPER_TWEAKS_RADIUS
// (blocks, the game's own is 3) and MCX_MOD_CREEPER_TWEAKS_FUSE (ticks, 30). A creeper loaded
// from a save keeps the values saved with it.
#include <mcx/game/Creeper.h>

using namespace mcx;
using game::Creeper;
using game::Creeper_Creeper;

static const Mod mod("creeper_tweaks", "bigger creeper explosions");

MCX_OVERRIDE(mod, MCX_ADDR_Creeper_Creeper, Creeper_Creeper, (Creeper * self, game::Level* level)) {
    Creeper* creeper = Creeper_Creeper.original(self, level);
    creeper->explosionRadius() = int(mod.option("radius", 6));
    creeper->maxSwell() = int(mod.option("fuse", 30));
    static bool logged;
    if (!logged) { logged = true; mod.log("creeper made: radius %d, fuse %d", int(creeper->explosionRadius()), int(creeper->maxSwell())); }
    return creeper;
}
