// Writes down where the game places its structures, for testing world generation. MCX_MODS=structure_log
// MCX_MOD_STRUCTURE_LOG_RANGE=n: each kind of structure is also asked, once, about every chunk up to n chunks from the
// middle of the world. The same saved world gives the same answers, so two versions of the code can be compared.
#include <mcx/sdk.h>

#include <iterator>
#include <mutex>
#include <set>
#include <map>

using namespace mcx;

static const Mod mod("structure_log", "logs every structure that is placed");

static thread_local bool asking = false;

// remembers a structure for the maps that lead to it: the kind and the chunk it is in
static constexpr Function<0x827FE6C8, void(uint32_t settings, uint32_t kind, int32_t x, int32_t z)> rememberStructure{};

MCX_OVERRIDE(mod, 827FE6C8, rememberStructure, (uint32_t settings, uint32_t kind, int32_t x, int32_t z)) {
    if (asking) return;                      // a question must not add the structure to the world's list
    static const char* const names[] = {"structure 0", "stronghold", "mineshaft", "village", "ravine", "structure 5", "End portal", "ocean monument", "End city", "woodland mansion", "buried treasure", "shipwreck"};
    mod.log("%s at chunk %d %d", kind < std::size(names) ? names[kind] : "unknown structure", x, z);
    rememberStructure.original(settings, kind, x, z);
}

// looks a chunk up among the starts of a kind of structure; the game does this for every kind before it asks whether one begins there
static constexpr Function<0x825CA5B0, uint32_t(uint32_t result, uint32_t starts, uint32_t chunk)> findStart{};
constexpr uint32_t StartsInFeature = 56;
// the kinds of structure by their tables of virtual functions
static const std::map<uint32_t, const char*> kinds{
    {0x820580DC, "ocean monument"}, {0x820881D0, "woodland mansion"}, {0x8206BD88, "shipwreck"}, {0x82016D10, "buried treasure"},
    {0x82086610, "village"}, {0x8204E2F0, "mineshaft"}, {0x8207C8F4, "stronghold"}, {0x82058188, "ocean ruin"},
    {0x82067C24, "temple"}, {0x8202C408, "End city"}, {0x82052AA4, "Nether fortress"}};
constexpr int IsFeatureChunk = 11;           // virtual slot

MCX_OVERRIDE(mod, 825CA5B0, findStart, (uint32_t result, uint32_t starts, uint32_t chunk)) {
    static const int range = int(mod.option("range", 0));
    static std::mutex lock;
    static std::set<uint32_t> asked;
    const uint32_t feature = starts - StartsInFeature;
    const uint32_t kind = range > 0 && !asking && feature ? uint32_t(at<be<uint32_t>>(feature)) : 0;
    bool first = false;
    const auto known = kinds.find(kind);          // other maps are looked through with the same function
    if (known != kinds.end()) { std::lock_guard guard(lock); first = asked.insert(kind).second; }
    if (first) {
        asking = true;
        int found = 0;
        for (int x = -range; x <= range; x++)
            for (int z = -range; z <= range; z++)
                if (vcall<bool>(feature, IsFeatureChunk, x, z, 0)) { found++; mod.log("asked: %s at chunk %d %d", known->second, x, z); }
        mod.log("asked: %s, %d in all", known->second, found);
        asking = false;
    }
    return findStart.original(result, starts, chunk);
}
