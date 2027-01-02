// Tries out what a short play session rarely meets, near the first player: what mobs drop, what potions do, and mobs that are hard to find.
// Everything is written to the log, so that two versions of the code can be compared line by line. MCX_MODS=play_check
// MCX_MOD_PLAY_CHECK_LOOT=n: how many times each kind of mob drops its loot (default 10), each time with its own fixed random seed.
// MCX_MOD_PLAY_CHECK_POTIONS=1, MCX_MOD_PLAY_CHECK_MOBS=1: throw each kind of potion at the player; place a shulker and a parrot.
// MCX_MOD_PLAY_CHECK_START=n: ticks to wait once a player is there (default 200).
// MCX_MOD_PLAY_CHECK_END=1: afterwards the player goes to the End, and then to MCX_MOD_PLAY_CHECK_X, _Y and _Z there, seen from six sides.
// MCX_MOD_PLAY_CHECK_SCAN=world:x:z:r,...: each of these worlds (0 the surface, -1 the Nether, 1 the End) makes the chunks up to r chunks from
// chunk x z, and every block in them goes into the log as a checksum for each chunk and a count of each kind of block.
// MCX_MOD_PLAY_CHECK_SOUNDS=1: instead of all that, every sound that the game knows is played at the player, each at a pitch of its own, and
// the name, loudness and pitch of every sound that reaches the sound library go into the log.
#include <mcx/sdk.h>

#include <cstdio>
#include <cstdlib>
#include <iterator>
#include <map>
#include <mutex>
#include <set>
#include <string>
#include <vector>

using namespace mcx;

static const Mod mod("play_check", "tries out loot, potions and rare mobs");

namespace {
namespace field {
constexpr uint32_t clientSide = 0x15C, players = 0xA4, dimension = 0x124;       // of a level
constexpr uint32_t level = 0xF8, x = 0x118, y = 0x120, z = 0x128;       // of an entity
constexpr uint32_t random = 0x1E4, lootSeed = 0x708;                     // of a mob: its random number generator, and a seed for its loot
constexpr uint32_t count = 0x8, item = 0x10, damage = 0x1C;             // of an item stack
}
namespace slot { constexpr int getType = 23, getTileAndData = 12, changeDimension = 170, dropFromLootTable = 306; }
constexpr uint32_t CompoundTagBytes = 48, StringBytes = 32, SharedBytes = 8, LongestText = 128;
constexpr int TheEnd = 1;

constexpr Function<0x82AE5180, uint32_t(uint32_t size)> operatorNew{};
constexpr Function<0x8222B530, void(uint32_t string, uint32_t characters)> makeString{};
constexpr Function<0x822F5CB8, uint32_t(uint32_t tag)> makeTag{};
constexpr Function<0x822F62D0, void(uint32_t tag, uint32_t key, uint32_t value)> putString{};
constexpr Function<0x822F5F30, void(uint32_t tag, uint32_t key, int32_t value)> putByte{};
constexpr Function<0x822F5E98, void(uint32_t tag, uint32_t key, uint32_t value)> putTag{};
constexpr Function<0x824CAFB0, void(uint32_t result, uint32_t tag, uint32_t level, double x, double y, double z, uint32_t add)> loadEntity{};
constexpr Function<0x824BC088, void(uint32_t entity, uint32_t level)> addEntity{};
constexpr Function<0x8298E358, void(uint32_t player, double x, double y, double z, float yaw, float pitch)> turnTo{};
constexpr Function<0x824FDBD8, void(uint32_t random, uint64_t seed)> setSeed{};
constexpr Function<0x823BF9E0, uint32_t(uint32_t item)> itemId{};
constexpr Function<0x823DFFD8, uint32_t(uint32_t self, uint32_t level, double x, double y, double z, uint32_t stack)> makeItemEntity{};
constexpr Function<0x824563E0, uint32_t(uint32_t effect)> effectOf{};          // asked whenever an entity gets an effect
constexpr Function<0x824002D0, void(uint32_t level, uint64_t time)> setGameTime{};

constexpr Function<0x8258D3F8, uint32_t(uint32_t event)> registerSound{};
constexpr Function<0x8234C038, void(uint32_t entity, uint32_t event, double volume, double pitch)> playSound{};
constexpr Function<0x82B34518, uint32_t(uint32_t queue, uint32_t details, uint32_t bytes, uint32_t flags)> attachDetails{};
constexpr Function<0x82B34C48, uint32_t(uint32_t queue, uint32_t name)> startSound{};

constexpr uint32_t netherType = 0x82C6AB0C, endType = 0x82C6AB10;          // where the game keeps what it knows about these worlds
constexpr uint32_t genericDamage = 0x82C67894;           // where the game keeps its damage source for no cause in particular

uint32_t word(uint32_t address) { return at<be<uint32_t>>(address); }
double number(uint32_t address) { return at<be<double>>(address); }

// a string of the game's, in memory that stays (this is a test: a few are made, none is freed)
uint32_t text(const char* characters) {
    StackSpace space(2 * LongestText);
    const uint32_t wide = toAddress(space.get());
    uint32_t i = 0;
    for (; characters[i] && i + 1 < LongestText; i++) at<be<uint16_t>>(wide + 2 * i) = uint16_t(characters[i]);
    at<be<uint16_t>>(wide + 2 * i) = 0;
    const uint32_t string = operatorNew(StringBytes);
    makeString(string, wide);
    return string;
}

uint32_t newTag() { return makeTag(operatorNew(CompoundTagBytes)); }

const char* dropping = nullptr;         // the mob whose loot is being dropped
const char* thrown = nullptr;           // the potion that was thrown last
int dropped = 0;

// makes the entity that a tag describes; 0 if the game does not know it
uint32_t makeEntity(uint32_t result, uint32_t tag, uint32_t level, double x, double y, double z) {
    at<be<uint32_t>>(result) = 0;
    at<be<uint32_t>>(result + 4) = 0;
    loadEntity(result, tag, level, x, y, z, 0);
    return word(result);
}

const char* const mobs[] = {"cow", "pig", "chicken", "sheep", "mooshroom", "rabbit", "squid", "horse", "donkey", "llama", "parrot", "polar_bear", "turtle", "cod", "salmon",
    "pufferfish", "tropical_fish", "dolphin", "zombie", "husk", "drowned", "zombie_villager", "zombie_pigman", "skeleton", "stray", "wither_skeleton", "creeper", "spider",
    "cave_spider", "enderman", "witch", "blaze", "ghast", "magma_cube", "slime", "guardian", "elder_guardian", "shulker", "villager_golem", "snowman", "vindication_illager",
    "evocation_illager", "vex", "phantom", "silverfish", "endermite"};
const char* const potions[] = {"night_vision", "invisibility", "leaping", "fire_resistance", "swiftness", "slowness", "water_breathing", "healing", "strong_healing", "harming",
    "poison", "long_poison", "regeneration", "strong_regeneration", "strength", "strong_strength", "weakness", "slow_falling", "turtle_master"};

void dropLoot(uint32_t level, const char* name, double x, double y, double z) {
    static const int times = int(mod.option("loot", 10));
    StackSpace space(SharedBytes);
    const uint32_t shared = toAddress(space.get()), tag = newTag();
    putString(tag, text("id"), text((std::string("minecraft:") + name).c_str()));
    for (int i = 0; i < times; i++) {
        const uint32_t mob = makeEntity(shared, tag, level, x, y, z);
        if (!mob) { mod.log("%s: the game does not make one", name); return; }
        dropping = name;
        dropped = i;
        constexpr uint64_t FirstSeed = 1000;
        at<be<uint64_t>>(mob + field::lootSeed) = FirstSeed + i;
        setSeed(word(mob + field::random), FirstSeed + i);          // what a mob drops besides its table goes by its own generator
        vcall<void>(mob, slot::dropFromLootTable, uint32_t(i % 2), int32_t(i % 4), word(genericDamage));          // killed by a player or not, looting 0 to 3
        dropping = nullptr;
    }
    mod.log("loot of %s: done", name);
}

void throwPotion(uint32_t level, const char* name, double x, double y, double z) {
    StackSpace space(SharedBytes);
    const uint32_t shared = toAddress(space.get()), tag = newTag(), stack = newTag(), details = newTag();
    putString(tag, text("id"), text("minecraft:potion"));
    putString(stack, text("id"), text("minecraft:splash_potion"));
    putByte(stack, text("Count"), 1);
    putString(details, text("Potion"), text((std::string("minecraft:") + name).c_str()));
    putTag(stack, text("tag"), details);
    putTag(tag, text("Potion"), stack);
    if (!makeEntity(shared, tag, level, x, y, z)) { mod.log("potion %s: not made", name); return; }
    thrown = name;
    mod.log("potion %s thrown", name);
    addEntity(shared, level);
}

struct Scan { int world, x, z, radius; bool done; };
std::vector<Scan>& scans() {
    static std::vector<Scan> all = [] {
        std::vector<Scan> v;
        const char* wanted = getenv("MCX_MOD_PLAY_CHECK_SCAN");
        Scan s{};
        for (int used = 0; wanted && std::sscanf(wanted, "%d:%d:%d:%d%n", &s.world, &s.x, &s.z, &s.radius, &used) == 4; ) {
            v.push_back(s);
            wanted += used;
            if (*wanted++ != ',') break;
        }
        return v;
    }();
    return all;
}

void scan(uint32_t level, const Scan& s) {
    constexpr int ChunkBlocks = 16, Height = 256, DataBits = 4;
    constexpr uint64_t ChecksumStart = 0xCBF29CE484222325ull, ChecksumFactor = 0x100000001B3ull;          // FNV-1a
    std::map<uint32_t, int> kinds;
    auto each = [&](auto chunk) { for (int cx = s.x - s.radius; cx <= s.x + s.radius; cx++) for (int cz = s.z - s.radius; cz <= s.z + s.radius; cz++) chunk(cx, cz); };
    auto tile = [&](int x, int y, int z) { return vcall<uint32_t>(level, slot::getTileAndData, int32_t(x), int32_t(y), int32_t(z)); };
    each([&](int cx, int cz) { tile(cx * ChunkBlocks, 0, cz * ChunkBlocks); });          // first all of them are made: a structure reaches into its neighbours
    each([&](int cx, int cz) {
        uint64_t checksum = ChecksumStart;
        for (int x = 0; x < ChunkBlocks; x++) for (int z = 0; z < ChunkBlocks; z++) for (int y = 0; y < Height; y++) {
            const uint32_t t = tile(cx * ChunkBlocks + x, y, cz * ChunkBlocks + z);
            checksum = (checksum ^ t) * ChecksumFactor;
            kinds[t]++;
        }
        mod.log("world %d, chunk %d %d: %016llx", s.world, cx, cz, (unsigned long long)checksum);
    });
    for (const auto& [t, count] : kinds) mod.log("world %d, around chunk %d %d: %d x block %u:%u", s.world, s.x, s.z, count, t >> DataBits, t & ((1 << DataBits) - 1));
}

void place(uint32_t level, const char* name, double x, double y, double z) {
    StackSpace space(SharedBytes);
    const uint32_t shared = toAddress(space.get()), tag = newTag();
    putString(tag, text("id"), text((std::string("minecraft:") + name).c_str()));
    if (!makeEntity(shared, tag, level, x, y, z)) { mod.log("%s: the game does not make one", name); return; }
    addEntity(shared, level);
    mod.log("%s placed", name);
}
}

MCX_OVERRIDE(mod, 823DFFD8, makeItemEntity, (uint32_t self, uint32_t level, double x, double y, double z, uint32_t stack)) {
    if (dropping) {
        const uint32_t item = word(stack);
        mod.log("loot of %s, %d: %u x item %u, damage %u", dropping, dropped, word(item + field::count), itemId(word(item + field::item)), word(item + field::damage));
    }
    return makeItemEntity.original(self, level, x, y, z, stack);
}

MCX_OVERRIDE(mod, 824563E0, effectOf, (uint32_t effect)) {
    static std::mutex lock;
    static std::set<std::string> seen;          // the same effect is asked about again and again while it lasts
    std::lock_guard guard(lock);
    if (thrown) {
        std::string words;
        for (uint32_t o = 0; o < 0x10; o += 4) { char w[12]; snprintf(w, sizeof w, " %08X", word(effect + o)); words += w; }
        if (seen.insert(words).second) mod.log("potion %s: effect%s", thrown, words.c_str());
    }
    return effectOf.original(effect);
}

// The server tells each of its worlds the time once per tick.
std::vector<uint32_t>& soundEvents() { static std::vector<uint32_t> all; return all; }

MCX_OVERRIDE(mod, 8258D3F8, registerSound, (uint32_t event)) {
    const uint32_t registered = registerSound.original(event);
    soundEvents().push_back(registered);
    return registered;
}

// what the next sound of this thread is played with
thread_local float soundVolume = 0, soundPitch = 0;
MCX_OVERRIDE(mod, 82B34518, attachDetails, (uint32_t queue, uint32_t details, uint32_t bytes, uint32_t flags)) {
    constexpr uint32_t Volume = 12, Pitch = 16;
    if (details && bytes > Pitch) { soundVolume = at<be<float>>(details + Volume); soundPitch = at<be<float>>(details + Pitch); }
    return attachDetails.original(queue, details, bytes, flags);
}

MCX_OVERRIDE(mod, 82B34C48, startSound, (uint32_t queue, uint32_t name)) {
    if (mod.option("sounds", 0) > 0) mod.log("sound %s: volume %.4f, pitch %.4f", &at<char>(name), soundVolume, soundPitch);
    return startSound.original(queue, name);
}

// one sound after another
void playSounds(uint32_t player, int now) {
    constexpr int Between = 4;
    constexpr double LowestPitch = 0.6, PitchStep = 0.002;
    const size_t i = size_t(now / Between);
    if (now % Between || i > soundEvents().size()) return;
    if (i == soundEvents().size()) { mod.log("all %zu sounds are played", i); return; }
    playSound(player, soundEvents()[i], 1.0, LowestPitch + PitchStep * double(i));
}

MCX_OVERRIDE(mod, 824002D0, setGameTime, (uint32_t level, uint64_t time)) {
    setGameTime.original(level, time);
    if (at<uint8_t>(level + field::clientSide)) return;
    if (!scans().empty()) {
        constexpr int BeforeScans = 300;          // calls, of which the three worlds make one each per tick
        static int calls = 0;
        calls++;
        const uint32_t type = vcall<uint32_t>(word(level + field::dimension), slot::getType);
        const int world = type == word(netherType) ? -1 : type == word(endType) ? 1 : 0;
        static std::set<uint32_t> met;
        if (met.insert(level).second) mod.log("world %d is there; %zu places to look at", world, scans().size());
        if (calls >= BeforeScans) for (Scan& s : scans()) if (s.world == world && !s.done) { s.done = true; scan(level, s); return; }
        return;
    }
    const uint32_t first = word(level + field::players);
    if (first == word(level + field::players + 4)) return;
    const uint32_t player = word(first);
    static const int start = int(mod.option("start", 200));
    constexpr int BetweenMobs = 2, BetweenPotions = 40, BeforeTheEnd = 300, BeforeTheCity = 40, AtEachPlace = 400;
    static int ticks = 0;
    static uint32_t firstLevel = level;
    const int now = ticks++ - start;
    if (now < 0) return;
    if (mod.option("sounds", 0) > 0) { playSounds(player, now); return; }
    const double x = number(player + field::x), y = number(player + field::y), z = number(player + field::z);
    if (level != firstLevel) {
        // held in the air at one place after another around the middle, looking at it
        struct View { double x, y, z; float yaw; };
        static const View views[] = {{0, 20, -50, 0}, {50, 20, 0, 90}, {0, 20, 50, 180}, {-50, 20, 0, -90}, {0, 60, -30, 0}, {0, 0, -30, 0}};
        constexpr float DownALittle = 35;
        static int there = 0;
        const int view = (there++ - BeforeTheCity) / AtEachPlace;
        if (there > BeforeTheCity && view < int(std::size(views))) {
            const View& v = views[view];
            turnTo(player, mod.option("x", 0) + v.x, mod.option("y", 100) + v.y, mod.option("z", 0) + v.z, v.yaw, DownALittle);
            if ((there - 1 - BeforeTheCity) % AtEachPlace == 0) mod.log("the player is moved to view %d", view);
        }
        return;
    }
    const int lootEnds = int(std::size(mobs)) * BetweenMobs;
    if (now < lootEnds) {
        if (now % BetweenMobs == 0 && mod.option("loot", 10) > 0) dropLoot(level, mobs[now / BetweenMobs], x + 20, y + 20, z);
        return;
    }
    int next = lootEnds;
    if (mod.option("potions", 0) > 0) {
        const int i = (now - next) / BetweenPotions;
        if (i < int(std::size(potions))) {
            if ((now - next) % BetweenPotions == 0) throwPotion(level, potions[i], x, y + 3, z);
            return;
        }
        next += int(std::size(potions)) * BetweenPotions;
    }
    if (now == next && mod.option("mobs", 0) > 0) {
        place(level, "shulker", x + 3, y, z + 1);
        place(level, "shulker", x - 3, y, z - 1);
        place(level, "parrot", x + 2, y, z - 2);
    }
    if (now == next + BeforeTheEnd && mod.option("end", 0) > 0) {
        mod.log("the player goes to the End");
        StackSpace space(SharedBytes);
        vcallResultFirst<void>(player, slot::changeDimension, toAddress(space.get()), int32_t(TheEnd));
    }
}
