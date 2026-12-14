// Checks the SDK against the running game: globals, fields, calls with strings and floats, and
// block ids that match Java's. MCX_MODS=sdk_selftest
#include <mcx/game/Block.h>

using namespace mcx;
using game::Block;
using game::Blocks;

static const Mod mod("sdk_selftest", "checks the SDK against the game");

static const OnBlocksReady test{mod, [] {
    int checks = 0, failures = 0;
    auto check = [&](bool ok, const char* what) {
        checks++;
        if (!ok) { failures++; mod.log("FAILED: %s", what); }
    };
    struct Expected { const char* name; Block* global; int id; float destroyTime; };
    const Expected blocks[] = {
        {"stone", Blocks::stone, 1, 1.5f},      {"grass", Blocks::grass, 2, 0.6f},
        {"dirt", Blocks::dirt, 3, 0.5f},        {"cobblestone", Blocks::cobblestone, 4, 2.0f},
        {"bedrock", Blocks::bedrock, 7, game::Block::UNBREAKABLE}, {"obsidian", Blocks::obsidian, 49, 50.0f},
    };
    for (const Expected& e : blocks) {
        game::TempString name(e.name);
        check(name.get()->text() == e.name, "a game string holds what it was made from");
        check(e.global && Block::byName(name.get()) == e.global, e.name);
        if (!e.global) continue;
        check(Block::getId(e.global) == e.id, "block id");
        check(e.global->destroyTime() == e.destroyTime, "destroy time");
    }
    // a float argument, in and back out through a field
    Block* dirt = Blocks::dirt;
    float time = dirt->destroyTime();
    Block::setDestroyTime(dirt, 0.25f);
    check(dirt->destroyTime() == 0.25f, "float argument");
    dirt->destroyTime() = time;
    mod.log("%d checks, %d failures", checks, failures);
}};
