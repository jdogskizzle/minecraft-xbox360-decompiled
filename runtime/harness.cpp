// The differential test harness (sdk/include/mcx/harness.h). MCX_HARNESS=<runs per method> starts it
// once the game has created its registries, instead of letting the title go on.
//   MCX_HARNESS_SEED=<n>      random seed (default 1)
//   MCX_HARNESS_ONLY=<text>   only methods whose name contains the text (or one of several, with commas between them)
//                             ^<text>: only methods whose name starts with the text
//   MCX_HARNESS_EXACT=1       undo and compare everything that is written, also outside the sandbox, in every run and not just in one that differs (slower)
//   MCX_HARNESS_CALLS=<n>     how many mocked calls a run may make before it counts as an endless loop (default 4000)
//   MCX_HARNESS_ONES=1        a canned "yes" is the address of an object too: for code that takes it for one
//   MCX_HARNESS_VERBOSE=1     print every difference, not just the first few of each method
#include "guest.h"
#include <xmmintrin.h>
#include <mcx/harness.h>
#include <algorithm>
#include <array>
#include <csetjmp>
#include <csignal>
#include <execinfo.h>
#include "thread.h"
#include <mcx/gen/symbols.h>
#include <chrono>
#include <cstring>
#include <fstream>
#include <filesystem>
#include <map>
#include <set>
#include <poll.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <sys/wait.h>
#include <unistd.h>
#include <atomic>
#include <thread>

namespace mcx { void keepHeaps(); void putHeapsBack(); }          // memory.cpp

namespace mcx::harness {

thread_local __jmp_buf_tag* guard = nullptr;
thread_local uint32_t faultAddress = 0;
thread_local bool faultWasNull = false;
thread_local bool faultWasDivision = false;
bool nullPageClosed = false;
bool neutralObject = false;            // see NeutralObject
thread_local char fatalText[200] = "";       // what fatal() said, when that is what ended the guarded run
thread_local int demandPages = 0;      // set while guarded() runs; the fault handler jumps to it

struct Page { std::vector<uint8_t> before, after; };          // of memory that a run changed
// Undoing exactly what a run wrote, wherever that was: while a run is watched, the guest's memory can only be read, and the first
// write to a page keeps a copy of it. This is slow, so it is only done for a run that differed without it: an artificial object leads
// to memory outside the sandbox (tables behind the mock object, say), and what the game's code left there the rewrite would find.
namespace undo {
constexpr uint32_t PAGE_BYTES = 0x1000, MOST_PAGES = 16000;          // each page kept splits a mapping, of which a process can have 65530
bool wanted = false, watching = false;
uint32_t realRunsFor = 0;                                   // the sandbox of a test with real callees, whose runs are watched from guarded(); with mocked ones MockRun does it
uint32_t blockAt = 0, blockBytes = 0;                       // the sandbox itself is put back by between()
uint32_t kept = 0;
uint32_t keptAt[MOST_PAGES];
uint8_t* copies = nullptr;
std::vector<uint8_t> behindTheBlock;                        // between the end of the sandbox and the end of its last page
void watch(uint32_t block, uint32_t bytes);
void watchRealRun();
void letGo();                                               // the run is over
void putBack();
std::map<uint32_t, Page> changedPages();                    // what the last watched run wrote
bool keepPage(uint32_t address);                            // true if a write there failed only because memory is closed
void opened(uint32_t page);                                 // a page that can be written from now on, to be closed again before the next run
}

// The objects that the code under test makes: with calls mocked, operator new hands out pieces of this memory, the same ones to the
// game's code and to the rewrite, and what each of the two leaves in them is compared.
namespace made {
constexpr uint32_t ROOM = 0x60000, LARGEST = 0x20000, GAP = 16;
uint32_t at = 0, used = 0, mostUsed = 0;
std::vector<uint8_t> initial, afterGame, afterGameBefore;
}
// MCX_HARNESS_ONES=1: the canned answer that stands for "yes" is also the address of an object, one of its own. With a plain 1, code that
// takes the answer for an object reads and writes at address 1, over what it wrote through an answer of 0: a stack address half over
// another number is different in the two versions, though both do the same.
namespace one {
constexpr uint32_t ROOM = 0x2000, PLACE = 0x1001;          // an address of which the last byte is 1, with room before it
uint32_t at = 0;
}
// The game's own memory outside the sandbox that a watched run changed (see undo): the pages as the game's code left them.
std::map<uint32_t, Page> outsideAfterGame, outsideAfterGameBefore;
bool leaveOutVarying = false;          // the game's code ran twice: where its own two results differ, nothing can be compared

namespace {
std::vector<uint32_t> mappedOnDemand;      // pages demandPage() has handed out
// memory the arguments point at when that is outside the sandbox: saved before the game's code runs, put back after
// how much is put back behind each pointer; MCX_HARNESS_REACH=<bytes> for code that writes further away (a cache of a section's blocks)
const uint32_t REACH = [] { const char* wanted = getenv("MCX_HARNESS_REACH"); return wanted && *wanted ? uint32_t(std::strtoul(wanted, nullptr, 0)) : 0x1000u; }();
struct Outside {
    uint32_t address; std::vector<uint8_t> bytes;
    explicit Outside(uint32_t at) : address(at), bytes(REACH) {}
};
std::vector<Outside> pointedAt;
constexpr uint32_t BELOW = 0x1000;       // how far under the block a second base's methods may reach (their `this` is the block)
constexpr uint32_t BLOCK = 0x5800, RANDOM = 0x5700, ARGUMENT = 0x5600, MOCK = 0x5000, MOCK_VTABLE = 0x5100, OBJECT = 0x0, OBJECT_SIZE = 0x2000, LEVEL = 0x2000, LEVEL_SIZE = 0x800,
                   SYNCHED = 0x2800, VTABLE = 0x2C00, ITEMS = 0x3000, ITEM_COUNT = 64, SHAPES = 0x4600, CONSTANTS = 0x82010000;
uint32_t noop = 0;
constexpr int FLOAT_ARGUMENTS = 13;               // numbers are passed in f1 to f13
constexpr int COMPUTED_NUMBERS = 3;               // compilers take the higher ones for sums in between
constexpr uint32_t NO_FUNCTIONS = 0x81000000;      // guest addresses below the game's code
#define MCX_HEX_(x) 0x##x
#define MCX_HEX(x) MCX_HEX_(x)
constexpr uint32_t STRING_CONSTRUCTOR = MCX_HEX(MCX_ADDR_std_wstring_wstring), STRING_TIDY = MCX_HEX(MCX_ADDR_std_wstring__Tidy), OPERATOR_DELETE = 0x82B8E638, THROWS_OUT_OF_RANGE = 0x82AE5FA0, WCSLEN = 0x82B8EEA0, STRING_ASSIGN = 0x82228648, STRING_ASSIGN_CSTR = 0x8222B130;
std::vector<Case>& cases() { static std::vector<Case> v; return v; }

// Memory that does not matter to the code but must not make a difference: random words, mostly
// small numbers and plausible floats so that arithmetic on them behaves.
void scramble(uint32_t at, uint32_t size, Rng& rng) {
    for (uint32_t o = 0; o < size; o += 4) {
        uint32_t v;
        switch (rng.next() % 10) {
            case 0: case 1: case 2: case 3: v = rng.next() % 64; break;
            case 4: case 5: case 6: { float f = rng.real(-100, 100); std::memcpy(&v, &f, 4); break; }
            case 7: v = 0; break;
            case 8: {                                  // just below, at and just above the limits code likes to compare against
                static const int32_t edges[] = {-1, 1, 2, 3, 4, 5, 7, 8, 9, 10, 15, 16, 17, 19, 20, 21, 29, 30, 31, 32, 99, 100, 101, 199, 200, 201, 299, 300, 301, 599, 600, 601, 1199, 1200, 1201, 6000, 6001};
                v = uint32_t(edges[rng.next() % (sizeof edges / sizeof edges[0])]);
                break;
            }
            default: v = rng.next();
        }
        store32(at + o, v);
    }
}
} // namespace

bool callsAreMocked = false;
std::vector<uint32_t>& needed() { static std::vector<uint32_t> v; return v; }
struct Item { uint32_t accessorGlobal, vtable; bool flag; };      // a synched value the entities use, and its item class
std::vector<Item>& items() { static std::vector<Item> v; return v; }
uint32_t defaultItemVtable = 0;
struct SecondBase { uint32_t primary, offset, vtable; };      // a class's vtable for a second base, and where its pointer goes
std::vector<SecondBase>& secondBases() { static std::vector<SecondBase> v; return v; }
uint32_t argumentObject(const Sandbox& sandbox, int copy, int index) { return sandbox.block[copy] + ARGUMENT + 0x40 * uint32_t(index & 3); }
void noopFunction(uint32_t address) { noop = address; }
void declareSecondBase(uint32_t primary, uint32_t offset, uint32_t vtable) { secondBases().push_back({primary, offset, vtable}); }
struct Shape { uint32_t key; int argument; uint32_t offset; Fixture kind; };
std::vector<Shape>& shapes() { static std::vector<Shape> v; return v; }
void declareFixture(uint32_t key, int argument, uint32_t offset, Fixture kind) { shapes().push_back({key, argument, offset, kind}); }

// Puts the declared data of a class into its sandbox (SHAPES is a part of the block nothing else uses).
void shape(uint32_t block, uint32_t key, Rng& r) {
    uint32_t next = block + SHAPES;
    auto room = [&](uint32_t bytes) { uint32_t at = next; next += bytes; return at; };
    auto object = [&] { uint32_t pick = r.next() % 6; return pick < 4 ? block + ARGUMENT + 0x40 * pick : block + MOCK; };
    auto list = [&](uint32_t at) {
        uint32_t entries = room(16), count = r.next() % 5;
        for (uint32_t i = 0; i < 4; i++) store32(entries + 4 * i, object());
        store32(at, entries); store32(at + 4, entries + 4 * count);
    };
    auto table = [&](uint32_t at) {
        uint32_t numbers = room(0x40);
        for (uint32_t i = 0; i < 0x40; i += 4) store32(numbers + i, r.next() & 0x0F0F0F0F);
        store32(at, numbers);
    };
    auto lists = [&](uint32_t at) {                       // returns how many
        uint32_t pointers = room(16), count = r.next() % 4;
        for (uint32_t i = 0; i < count; i++) {
            uint32_t one = room(16), numbers = room(16), size = r.next() % 8 ? 1 + r.next() % 3 : 0;
            for (uint32_t n = 0; n < 4; n++) store32(numbers + 4 * n, r.next());
            store32(one, numbers); store32(one + 4, numbers + 4 * size); store32(pointers + 4 * i, one);
        }
        store32(at, pointers); store32(at + 4, pointers + 4 * count);
        return count;
    };
    for (const Shape& s : shapes()) {
        if (s.key != key) continue;
        uint32_t at = (s.argument < 0 ? block + OBJECT : block + ARGUMENT + 0x40 * uint32_t(s.argument & 3)) + s.offset;
        if (s.kind == Fixture::List) list(at);
        else if (s.kind == Fixture::Table) table(at);
        else if (s.kind == Fixture::Image) store32(at, CONSTANTS);
        else if (s.kind == Fixture::Number) store32(at, r.next() % 32);
        else if (s.kind == Fixture::Lists) lists(at);
        else if (s.kind == Fixture::Object) store32(at, block + MOCK);
        else if (s.kind == Fixture::Level) store32(at, block + LEVEL);
        else if (s.kind == Fixture::Place) {
            static const int heights[] = {-1, 0, 255, 256};
            store32(at, r.next() % 48); store32(at + 8, r.next() % 48);
            store32(at + 4, r.next() % 3 ? r.next() % 256 : heights[r.next() % 4]);
        } else if (s.kind == Fixture::Grid) {
            constexpr uint32_t side = 3;
            uint32_t grid = room(8), rows = room(4 * side);
            store32(at - 8, r.next() % 2); store32(at - 4, r.next() % 2);
            store32(at, grid); store32(grid, rows); store32(grid + 4, side);
            for (uint32_t i = 0; i < side; i++) {
                uint32_t row = room(8), entries = room(4 * side);
                store32(rows + 4 * i, row); store32(row, entries); store32(row + 4, side);
                for (uint32_t n = 0; n < side; n++) store32(entries + 4 * n, r.next() % 5 ? block + MOCK : 0);
            }
        } else if (s.kind == Fixture::Bounds) {
            constexpr uint32_t most = 4, places = most * most * most;
            for (uint32_t axis = 0; axis < 3; axis++) {
                uint32_t low = r.next() % 3;
                store32(at + 4 * axis, low); store32(at + 12 + 4 * axis, low + r.next() % most);
            }
            uint32_t ids = room(2 * places), states = room(4 * places);
            for (uint32_t i = 0; i < places; i++) {
                uint32_t id = r.next() % 2 ? 0xFFFF : r.next() % 4096;
                store8(ids + 2 * i, id >> 8); store8(ids + 2 * i + 1, id);
                store32(states + 4 * i, r.next() % 2 ? block + MOCK : 0);
            }
            store32(at + 60, ids); store32(at + 64, states); store32(at + 76, block + MOCK);
        } else if (s.kind == Fixture::Material) {
            static const uint32_t materials[] = {0x82C6C168, 0x82C6C170, 0x82C6C14C};      // Material::water, lava, air
            uint32_t pick = r.next() % 6;
            store32(block + MOCK + s.offset, pick < 5 ? load32(materials[pick < 3 ? 0 : pick - 2]) : block + MOCK);
        }
        else if (s.kind == Fixture::Combinations) {
            uint32_t all = room(16), count = lists(all), places = room(16), values = room(16), pointers = load32(all);
            for (uint32_t i = 0; i < count; i++) {
                uint32_t one = load32(pointers + 4 * i), size = (load32(one + 4) - load32(one)) / 4;
                store32(places + 4 * i, load32(one) + 4 * (r.next() % 2 ? size : r.next() % (size + 1)));
            }
            static const int before[] = {-2, -1, 0};
            store32(at - 4, r.next() % 2 ? count : before[r.next() % 3]);
            store32(at, all); store32(at + 4, places); store32(at + 8, count); store32(at + 12, values); store32(at + 16, count);
        } else if (s.kind == Fixture::Definition) {
            uint32_t definition = room(0x40);
            store32(at, definition); store32(definition, block + MOCK);
            list(definition + 4); store32(definition + 0x14, CONSTANTS); table(definition + 0x1C); table(definition + 0x20);
        } else {
            uint32_t head = room(16), last = head;
            for (uint32_t i = r.next() % 4; i; i--) {
                uint32_t node = room(16);
                store32(last, node); store32(node + 4, last); store32(node + 8, object());
                last = node;
            }
            store32(last, head); store32(head + 4, last); store32(at, head);
        }
    }
}
struct BigArgument { uint32_t address = 0; std::vector<uint8_t> initial, afterGame; };
BigArgument bigArguments[8];

uint32_t bigArgument(Rng& rng, int copy, int index, uint32_t bytes) {
    constexpr uint32_t registry = 0x82C64AB4, firstEntry = 46, entries = 319, lastPlainId = 256, extraIds = 768;      // Block::REGISTRY
    BigArgument& big = bigArguments[index & 7];
    uint64_t seed = rng.next();
    if (copy) return big.address;
    if (big.initial.size() != bytes) { if (big.address) mcx::free(big.address); big.address = alloc(bytes, 0x10000); }
    Rng r{seed * 2 + 1};
    big.initial.resize(bytes);
    uint32_t value = 0, table = load32(registry);
    for (uint32_t i = 0; i + 1 < bytes; i += 2) {
        if (r.next() % 8 == 0) {
            uint32_t entry = r.next() % 4 ? r.next() % entries : 0;
            if (!table || !load32(table + 4 * (firstEntry + entry))) entry = 0;
            value = (entry > lastPlainId ? entry + extraIds : entry) << 4 | (r.next() & 15);
        }
        big.initial[i] = uint8_t(value >> 8); big.initial[i + 1] = uint8_t(value);
    }
    std::memcpy(ptr(big.address), big.initial.data(), bytes);
    big.afterGame.clear();
    return big.address;
}

struct FilledOnce { uint32_t address, bytes; };
std::vector<FilledOnce>& filledOnce() { static std::vector<FilledOnce> v; return v; }
void declareFilledOnce(uint32_t address, uint32_t bytes) { filledOnce().push_back({address, bytes}); }
void requireInitialised(uint32_t address) { needed().push_back(address); }
void declareData(uint32_t accessorGlobal, uint32_t itemVtable, bool flag) { items().push_back({accessorGlobal, itemVtable, flag}); if (!defaultItemVtable) defaultItemVtable = itemVtable; }
void add(Case c) { cases().push_back(std::move(c)); }

Sandbox::~Sandbox() { if (block[0]) mcx::free(block[0]); }

// "Already set up" flags of values that a game function fills in the first time it runs. Cleared before both
// runs, or the rewrite would find the work already done by the game's code.
constexpr uint32_t firstTimeFlags[] = {
    0x82C7F050,      // Turtle::registerGoals
    0x82C7CE94,      // Ocelot::registerGoals
    0x82C7F058,      // ZombieVillager::getInteractionTooltip
    0x82C7D238,      // Rabbit::registerGoals
    0x82CCF59C,      // LocalPlayer::awardStat (which item ids it has looked up)
    0x82C1FF18};     // Entity::_init (the next entity id, which it counts up)
void resetFirstTimeFlags() { for (uint32_t flag : firstTimeFlags) store32(flag, 0); }

// The game's own global data (the .data section of its executable). Every run starts from the same copy of it, and what
// the rewrite leaves there has to be what the game's code left.
constexpr uint32_t GLOBALS = 0x82C10000, GLOBALS_END = 0x82D18000, PAGE = 0x1000;
std::vector<uint8_t> globalsAtStart;
std::map<uint32_t, std::vector<uint8_t>> globalsAfterGame;      // the pages the game's run changed, as it left them

void resetGlobals(bool keepGameResult) {
    if (globalsAtStart.empty()) {
        globalsAtStart.assign(ptr(GLOBALS), ptr(GLOBALS_END));
        for (const FilledOnce& f : filledOnce()) std::memset(globalsAtStart.data() + (f.address - GLOBALS), 0, f.bytes);
    }
    globalsAfterGame.clear();
    for (uint32_t page = GLOBALS; page < GLOBALS_END; page += PAGE) {
        const uint8_t* start = globalsAtStart.data() + (page - GLOBALS);
        if (!std::memcmp(ptr(page), start, PAGE)) continue;
        if (keepGameResult) globalsAfterGame[page].assign(ptr(page), ptr(page) + PAGE);
        std::memcpy(ptr(page), start, PAGE);
    }
}

// The stack frame of whoever calls the method: a method may use the places for its own eight register arguments there, and nothing
// above them. A rewrite without a frame of its own that puts a ninth argument "on the stack" writes over its caller's variables.
constexpr uint32_t CALLERS_OWN = 80, CALLERS_END = 0xF0;          // the thread's first frame has 0x100 bytes above it
constexpr uint8_t UNTOUCHED = 0x5A;
std::vector<uint8_t> callersFrameAfterGame;
std::string callersFrameChanged;
std::vector<std::pair<uint32_t, uint8_t>> callersFrameWrites;          // all of them: where, and what
// A list with made-up bounds can lead the game's code over the whole stack, with the registers that the called functions keep there and
// put back. What it does after that is not what its code says. Above the arguments, its own caller's frame shows it.
constexpr uint32_t ARGUMENTS_END = 0xD0;
bool gameWipedTheStack = false;
extern int runsMade;
extern uint32_t stackBefore;
// What the game's first run left in memory, and then the rewrite.
struct Left { std::vector<uint8_t> block, made; std::map<uint32_t, Page> outside; std::map<uint32_t, std::vector<uint8_t>> globals; uint32_t at = 0; };          // at: where the block is
std::vector<Left> whatWasLeft;

struct Returned { uint64_t whole = 0, decimal = 0; };
Returned gameReturned;                // r3 and f1 after the first run of the game's code

// Something recognisable in all that nobody set: the unused stack and the registers that a call may change. Addresses of an object and
// small numbers, so that code that goes by it gets on, but goes another way than with the zeros that are there otherwise.
uint32_t junkObject = 0;
constexpr double JUNK_NUMBER = 5;
constexpr uint32_t JUNK_BELOW = 0x4000, JUNK_BELOW_A_CALL = 0x800;
// Below the stack pointer nothing is in use at the moment a function is called: what earlier calls left there goes too.
void fillDeadStack(const PPCContext& ctx, uint32_t bytes) {
    const uint32_t junk[] = {junkObject, 5, 0x01010101};
    for (uint32_t at = ctx.r1.u32 - bytes, i = 0; at < ctx.r1.u32; at += 4, i++) store32(at, junk[i % 3]);
}
void leaveJunk(PPCContext& ctx) {
    fillDeadStack(ctx, JUNK_BELOW);
    ctx.r11.u64 = ctx.r12.u64 = ctx.r0.u64 = junkObject;
    ctx.f0.f64 = 5;
}
extern bool otherLeftovers;
extern thread_local void* mock;
extern bool junkAtEntry;              // with real callees: at the next call of a function of the game's

uint8_t* callersFrame() { return g_base + abi::require().r1.u32 + CALLERS_OWN; }
void refillCallersFrame() { std::memset(callersFrame(), UNTOUCHED, CALLERS_END - CALLERS_OWN); }
// what the rewrite changed in its caller's frame and the game's code left alone
void lookAtCallersFrame() {
    if (callersFrameAfterGame.empty() || !callersFrameChanged.empty()) return;
    callersFrameWrites.clear();
    for (uint32_t o = 0; o < callersFrameAfterGame.size(); o++) {
        if (callersFrameAfterGame[o] != UNTOUCHED || callersFrame()[o] == UNTOUCHED) continue;
        callersFrameWrites.push_back({uint32_t(callersFrame() - g_base) + o, callersFrame()[o]});
        if (!callersFrameChanged.empty()) continue;
        char text[120];
        std::snprintf(text, sizeof text, "the rewrite writes into its caller's stack frame, at +%u", CALLERS_OWN + o);
        callersFrameChanged = text;
    }
}

// Lists with random ends never come to one. For a method that never gets through with an object full of random words, a second try
// with nearly all of them 0: lists are empty, counts are small, and what is left differs from run to run.
bool almostEmpty = false;
// A third try for what still has no end: no addresses at all in the object, arguments that are lists of nothing or of a few entries, and,
// once a run has made many calls, answers of the kind that end a loop (nothing, -1, the end mark of the synched values).
bool shortLists = false;
// A last try for what the test always has to stop before its end: what the two versions do until then is compared, and where they stop.
bool untilStopped = false;
constexpr size_t CALLS_UNTIL_STOPPED = 2000;          // enough of a loop that never ends
constexpr uint32_t LIST_BYTES = 16;          // entries of 4, 8 and 16 bytes all come to its end
constexpr uint32_t RING = 0x5500, RING_LINKS = 3, RING_BYTES = 0x20;          // in the sandbox, behind the mock object's methods
constexpr uint32_t PLAYERS = 0xD0;          // where the object that the conditions of the minigames are asked about keeps its list
constexpr size_t CALLS_BEFORE_ENDING = 100;
constexpr uint32_t ENDING_ANSWERS[] = {0, 0xFFFFFFFF, 127, 1, 0xFF};
void thinOut(uint32_t at, uint32_t size, Rng& rng) {
    constexpr uint32_t KEPT_ONE_IN = 8, SMALL = 4;
    for (uint32_t o = 0; o < size; o += 4) {
        const uint32_t v = load32(at + o);
        const bool keep = rng.next() % KEPT_ONE_IN == 0;
        store32(at + o, !keep ? 0 : v < 0x10000 || shortLists ? v % SMALL : v);
    }
}

bool prepare(Sandbox& sandbox, uint32_t vtable, Rng& rng) {
    if (!noop) return false;
    undo::realRunsFor = 0;
    if (undo::wanted && undo::kept) undo::putBack();          // what the test before this one left: every test starts from the same memory
    demandPages = 0;
    callersFrameAfterGame.clear();
    callersFrameChanged.clear();
    gameWipedTheStack = false;
    runsMade = 0;
    stackBefore = 0;
    whatWasLeft.clear();
    gameReturned = {};
    junkObject = sandbox.block[0] + MOCK;
    junkAtEntry = otherLeftovers && !callsAreMocked;
    refillCallersFrame();
    for (BigArgument& big : bigArguments) big.afterGame.clear();
    // memory outside the sandbox that earlier runs may have written through null or garbage pointers
    guarded([] { std::memset(g_base, 0, 0x2000); });
    guarded(clearEndsOfMemory);
    resetGlobals(false);
    resetFirstTimeFlags();
    for (uint32_t page : mappedOnDemand) madvise(ptr(page), 0x1000, MADV_DONTNEED);
    uint64_t seed = rng.next();
    if (!made::at) {
        made::at = alloc(made::ROOM, 0x10000);
        Rng content{0x6D616465};
        scramble(made::at, made::ROOM, content);
        made::initial.assign(ptr(made::at), ptr(made::at) + made::ROOM);
    }
    static const bool ones = getenv("MCX_HARNESS_ONES") != nullptr;
    if (ones && !one::at) one::at = alloc(one::ROOM, 0x10000);
    std::memcpy(ptr(made::at), made::initial.data(), made::ROOM);
    made::used = made::mostUsed = 0;
    made::afterGame.clear();
    outsideAfterGame.clear();
    leaveOutVarying = false;
    for (int copy = 0; copy < 1; copy++) {
        Rng r{seed * 2 + 1};
        uint32_t block = sandbox.block[0] = alloc(BLOCK, 0x10000);
        scramble(block, BLOCK, r);
        if (almostEmpty) thinOut(block, MOCK, r);
        store32(block + OBJECT, vtable);
        // An armor stand keeps its items in arrays the object points to; point them into the sandbox, where both runs
        // start from the same contents (garbage pointers would let the first run's writes show up in the second).
        if (vtable == 0x8200957Cu) {
            store32(block + OBJECT + 1536, block + 0x4000);
            store32(block + OBJECT + 1552, block + 0x4040);
        }
        // A mob keeps its hand and armour items in arrays that its object points to: point them at empty arrays of the
        // sandbox, because writes through a garbage pointer land outside it, where the second run finds what the first left.
        if (vtable != 0x8200957Cu) {
            store32(block + OBJECT + 1656, block + 0x4100);
            store32(block + OBJECT + 1680, block + 0x4140);
            std::memset(ptr(block) + 0x4100, 0, 0x80);
        }
        // the local player keeps its controls in an object that its pointer at +0x8A0 leads to; its code writes to them
        store32(block + OBJECT + 2208, block + 0x4300);
        // a server player keeps a list of entity ids to remove between two pointers: a short list inside the sandbox
        store32(block + OBJECT + 2188, block + 0x4400);
        store32(block + OBJECT + 2192, block + 0x4400 + 4 * (r.next() % 8));
        // a villager keeps its inventory behind a pointer: an object of the sandbox (mocked: its calls do nothing), because
        // reading through a garbage pointer shows what earlier runs left in memory and makes the two runs disagree
        if (vtable == 0x8208DA24u) store32(block + OBJECT + 1968, block + MOCK);
        for (const auto& second : secondBases()) if (second.primary == vtable) store32(block + OBJECT + second.offset, second.vtable);
        // the world: only whether this is a client matters so far
        store32(block + OBJECT + 0xF8, block + LEVEL);
        store32(block + OBJECT + 0x1E4, block + RANDOM);      // the entity's random number generator: an object in the sandbox, so that both runs see the same numbers
        store8(block + LEVEL + 0x15C, r.next() & 1);
        store32(block + LEVEL, block + VTABLE);               // the world's virtual functions all do nothing (or are mocked)
        // the synched values: the owner, then one item per value; each item is an object of the game's own
        // item class for that value's type, so that setting one runs the game's code
        store32(block + OBJECT + 0x1F8, block + SYNCHED);
        store32(block + SYNCHED, block + OBJECT);
        for (uint32_t i = 0; i < ITEM_COUNT; i++) {
            store32(block + SYNCHED + 4 + 4 * i, block + ITEMS + 16 * i);
            store32(block + ITEMS + 16 * i, defaultItemVtable);
        }
        for (const Item& item : items()) {
            uint32_t accessor = load32(item.accessorGlobal), id = accessor ? load32(accessor) : ITEM_COUNT;
            if (id < ITEM_COUNT) {
                store32(block + ITEMS + 16 * id, item.vtable); store32(block + ITEMS + 16 * id + 4, accessor);
                if (item.flag) store32(block + ITEMS + 16 * id + 12, (r.next() & 1) << 24);       // the byte is the first of the word
            }
        }
        // an object that mocked calls can return: its vtable's every entry is a function that does nothing
        store32(block + MOCK, block + MOCK_VTABLE);
        // When calls are mocked, every entry is an address of its own (of no function), so that calling the wrong method shows.
        auto method = [&](uint32_t slot) { return callsAreMocked ? NO_FUNCTIONS + 4 * slot : noop; };
        for (uint32_t i = 0; i < 0x100; i++) store32(block + MOCK_VTABLE + 4 * i, method(i));
        // An argument is either an object itself or a shared_ptr to one. Its first word points at the mock object, which
        // works as both: as the pointed-to object it has the mock vtable, and as a vtable its entries do nothing.
        for (uint32_t i = 1; i < 0x40; i++) store32(block + MOCK + 4 * i, method(i));
        for (uint32_t i = 0; i < 4; i++) store32(block + ARGUMENT + 0x40 * i, block + MOCK);
        if (shortLists) for (uint32_t i = 0; i < 4; i++) {          // where it begins, where it ends, and where its room ends
            const uint32_t end = block + MOCK + (r.next() & 1 ? LIST_BYTES : 0);
            store32(block + ARGUMENT + 0x40 * i + 4, end);
            store32(block + ARGUMENT + 0x40 * i + 8, end);
            for (uint32_t o = 0x0C; o < 0x40; o += 4) store32(block + ARGUMENT + 0x40 * i + o, block + RING);
            store32(block + ARGUMENT + 0x40 * i + PLAYERS, block + RING);
        }
        constexpr uint32_t TUTORIAL = 0x820AD84C;
        if (shortLists || vtable == TUTORIAL) for (uint32_t i = 0; i < RING_LINKS; i++) {          // a std::list of a few entries: next, previous, then what it holds
            const uint32_t link = block + RING + RING_BYTES * i;
            store32(link, block + RING + RING_BYTES * ((i + 1) % RING_LINKS));
            store32(link + 4, block + RING + RING_BYTES * ((i + RING_LINKS - 1) % RING_LINKS));
            for (uint32_t o = 8; o < RING_BYTES; o += 4) store32(link + o, block + MOCK);
        }
        shape(block, vtable, r);
        // the profile's first controller: an index into arrays of four on the stack, or -1 for none
        constexpr uint32_t PROFILE = 0x820EB754, PRIMARY_PAD = 0x72C, PADS = 4;
        if (vtable == PROFILE) store32(block + OBJECT + PRIMARY_PAD, r.next() % (PADS + 1) - 1);
        // who rides on an entity: a list of shared pointers, some to the entity that the first argument leads to, some without a count or an object
        constexpr uint32_t ENTITY = 0x820310D4, PASSENGERS = 0x14, MOST_PASSENGERS = 3, SHARED_POINTER = 8;
        if (vtable == ENTITY) {
            const uint32_t riders = block + SHAPES, count = r.next() % (MOST_PASSENGERS + 1);
            for (uint32_t i = 0; i < MOST_PASSENGERS; i++) {
                const uint32_t others[] = {block + MOCK, block + ARGUMENT + 0x40 * (r.next() & 3), 0};
                store32(riders + SHARED_POINTER * i, others[r.next() % 3]);
                store32(riders + SHARED_POINTER * i + 4, r.next() % 4 ? block + MOCK : 0);
            }
            store32(block + OBJECT + PASSENGERS, riders);
            store32(block + OBJECT + PASSENGERS + 4, riders + SHARED_POINTER * count);
        }
        // a tutorial: for each of its states a list of hints and one of tasks and the task at hand, then a list of messages
        constexpr uint32_t STATE = 0x4, MESSAGES = 0x18, HINTS = 0x50, TASKS = 0x310, CURRENT_TASK = 0x5D0, STATES = 44, LIST_STRIDE = 16, MOST_TASKS = 3;
        if (vtable == TUTORIAL) {
            const uint32_t tasks = block + SHAPES;
            for (uint32_t i = 0; i < MOST_TASKS; i++) store32(tasks + 4 * i, r.next() % 4 ? block + MOCK : 0);
            for (uint32_t list : {HINTS, TASKS}) for (uint32_t i = 0; i < STATES; i++) {
                store32(block + OBJECT + list + LIST_STRIDE * i, tasks);
                store32(block + OBJECT + list + LIST_STRIDE * i + 4, tasks + 4 * (r.next() % (MOST_TASKS + 1)));
            }
            for (uint32_t i = 0; i < STATES; i++) store32(block + OBJECT + CURRENT_TASK + 4 * i, r.next() & 1 ? block + MOCK : 0);
            store32(block + OBJECT + STATE, r.next() % STATES);
            store32(block + OBJECT + MESSAGES, block + RING);
        }
        // the game's side of the player: a list of pointers to what it owns, some of them empty
        constexpr uint32_t GAME_MODE = 0x820D668C, OWNED = 0x48, MOST_OWNED = 3;
        if (vtable == GAME_MODE) {
            for (uint32_t i = 0; i < MOST_OWNED; i++) store32(block + SHAPES + 4 * i, r.next() % 4 ? block + MOCK : 0);
            store32(block + OBJECT + OWNED, block + SHAPES);
            store32(block + OBJECT + OWNED + 4, block + SHAPES + 4 * (r.next() % (MOST_OWNED + 1)));
        }
        // the licence screen: its third argument, the group of screens that it belongs to, lists the screens that are there
        constexpr uint32_t LICENCE_SCREEN = 0x820B776C, GROUP = ARGUMENT + 2 * 0x40, SCREENS = 0x10, MOST_SCREENS = 3;
        if (vtable == LICENCE_SCREEN) {
            for (uint32_t i = 0; i < MOST_SCREENS; i++) store32(block + SHAPES + 4 * i, block + MOCK);
            store32(block + GROUP + SCREENS, block + SHAPES);
            store32(block + GROUP + SCREENS + 4, block + SHAPES + 4 * (r.next() % (MOST_SCREENS + 1)));
        }
        // a condition made of other conditions: a list of them, and the list of descriptions that its constructor makes them from
        constexpr uint32_t CONNECTIVE = 0x820A5DD8, CONDITIONS = 0x8, DESCRIPTIONS = 0x20, DESCRIPTION_BYTES = 12, KIND = 4, KINDS = 3, MOST_CONDITIONS = 4;
        if (vtable == CONNECTIVE) {
            const uint32_t conditions = block + SHAPES, descriptions = conditions + 4 * MOST_CONDITIONS;
            for (uint32_t i = 0; i < MOST_CONDITIONS; i++) {
                store32(conditions + 4 * i, block + MOCK);
                for (uint32_t o = 0; o < DESCRIPTION_BYTES; o += 4) store32(descriptions + DESCRIPTION_BYTES * i + o, o == KIND ? r.next() % KINDS : block + MOCK);
            }
            store32(block + OBJECT + CONDITIONS, conditions);
            store32(block + OBJECT + CONDITIONS + 4, conditions + 4 * (r.next() % (MOST_CONDITIONS + 1)));
            store32(block + ARGUMENT + DESCRIPTIONS, descriptions);
            store32(block + ARGUMENT + DESCRIPTIONS + 4, descriptions + DESCRIPTION_BYTES * (r.next() % (MOST_CONDITIONS + 1)));
        }
        // the pause menu's buttons: a list of their ids, which is searched to its end
        constexpr uint32_t PAUSE_MENU = 0x820C29F4, BUTTON_IDS = 0x370, BUTTONS = 9;
        if (vtable == PAUSE_MENU) {
            const uint32_t ids = block + SHAPES, count = r.next() % (BUTTONS + 1);
            for (uint32_t i = 0; i < BUTTONS; i++) store32(ids + 4 * i, r.next() % BUTTONS);
            store32(block + OBJECT + BUTTON_IDS, ids);
            store32(block + OBJECT + BUTTON_IDS + 4, ids + 4 * count);
        }
        if (neutralObject || getenv("MCX_HARNESS_NEUTRAL")) store32(block + OBJECT, block + MOCK);       // for a factory: what it is given is no object of its class
        sandbox.object[0] = sandbox.object[1] = block + OBJECT;
        sandbox.block[1] = block;
        { uint32_t mock = block + MOCK; guarded([&] { g_base[block + (mock >> 3) + 2524] = 0; }); }
        sandbox.initial.assign(ptr(block), ptr(block) + BLOCK);
        if (one::at) std::memcpy(ptr(one::at + one::PLACE), ptr(block + MOCK), BLOCK - MOCK);
        sandbox.below.assign(ptr(block) - BELOW, ptr(block));
        pointedAt.clear();
        for (uint32_t i = 0; i < 4; i++) {
            uint32_t target = load32(block + ARGUMENT + 0x40 * i);
            if (target < 0x2000 || (target >= block && target < block + BLOCK) || target > 0xFFFFF000u) continue;
            Outside saved(target);
            if (guarded([&] { std::memcpy(saved.bytes.data(), g_base + target, REACH); })) pointedAt.push_back(saved);
        }
        // the same for what the object's own first words point at (a list head, say, that the code writes through)
        for (uint32_t o = 0; o < 0x400; o += 4) {
            uint32_t target = load32(block + OBJECT + o);
            if (target < 0x2000 || (target >= block - BELOW && target < block + BLOCK) || target > 0xFFFFF000u) continue;
            bool known = false;
            for (const Outside& saved : pointedAt) known = known || (target >= saved.address && target < saved.address + REACH - 16);
            if (known) continue;
            Outside saved(target);
            if (guarded([&] { std::memcpy(saved.bytes.data(), g_base + target, REACH); })) pointedAt.push_back(saved);
        }
    }
    if (undo::wanted && !callsAreMocked) undo::realRunsFor = sandbox.block[0];
    return true;
}

void keepWhatIsAt(const Sandbox& sandbox, uint32_t address) {
    const uint32_t block = sandbox.block[0];
    if ((address >= block - BELOW && address < block + BLOCK) || address > 0xFFFFF000u - REACH) return;
    for (const Outside& saved : pointedAt) if (address >= saved.address && address < saved.address + REACH - 16) return;
    Outside saved(address);
    if (guarded([&] { std::memcpy(saved.bytes.data(), g_base + address, REACH); })) pointedAt.push_back(saved);
}

// A random generator that several objects share lies outside the sandbox. Its methods run for real, so without this the game's
// run would leave it further on and the rewrite would draw other numbers.
constexpr uint32_t RANDOM_CODE = 0x824FDC00, RANDOM_CODE_END = 0x824FE200;          // where the methods of Random are
void keepGenerator(uint32_t block, uint32_t function, uint32_t generator) {
    if (function < RANDOM_CODE || function >= RANDOM_CODE_END) return;
    // A run that is watched page by page is undone from what each page held before its first write. What is there now may have been
    // written by this very run (through a null pointer, say), and putting that back would show it to the next one.
    constexpr uint32_t CLEARED = 0x2000;          // the bottom of memory is emptied between two runs
    if (undo::watching || generator < CLEARED) return;
    Sandbox around{};
    around.block[0] = block;
    keepWhatIsAt(around, generator);
}

void between(Sandbox& sandbox) {
    if (callersFrameAfterGame.empty()) callersFrameAfterGame.assign(callersFrame(), callersFrame() + (CALLERS_END - CALLERS_OWN));
    for (uint32_t o = ARGUMENTS_END - CALLERS_OWN; o < CALLERS_END - CALLERS_OWN; o++) gameWipedTheStack |= callersFrame()[o] != UNTOUCHED;
    refillCallersFrame();
    for (BigArgument& big : bigArguments) if (big.address) {
        big.afterGame.assign(ptr(big.address), ptr(big.address) + big.initial.size());
    }
    sandbox.afterGame.assign(ptr(sandbox.block[0]), ptr(sandbox.block[0]) + BLOCK);
    const bool keep = whatWasLeft.size() < 2;
    if (whatWasLeft.empty()) gameReturned = {abi::require().r3.u64, abi::require().f1.u64};
    made::afterGameBefore = std::move(made::afterGame);
    made::afterGame.assign(ptr(made::at), ptr(made::at) + made::ROOM);
    outsideAfterGameBefore = std::move(outsideAfterGame);
    outsideAfterGame = undo::changedPages();
    // before anything is put back: a page that an earlier run touched may by now belong to the sandbox
    for (uint32_t page : mappedOnDemand) madvise(ptr(page), 0x1000, MADV_DONTNEED);
    std::memcpy(ptr(made::at), made::initial.data(), made::ROOM);
    undo::putBack();
    demandPages = 0;          // each version gets the same room: what the game's code used is not taken from the rewrite
    std::memcpy(ptr(sandbox.block[0]), sandbox.initial.data(), BLOCK);
    if (!sandbox.below.empty()) std::memcpy(ptr(sandbox.block[0]) - BELOW, sandbox.below.data(), BELOW);
    // what the game's code wrote through a null or garbage pointer goes too: the bottom of memory, and every page
    // that was only mapped because it was touched
    guarded([] { std::memset(g_base, 0, 0x2000); });
    guarded(clearEndsOfMemory);
    // a bit set in a table at an offset computed from the mock object's address (LocalPlayer::awardStat)
    { uint32_t mock = sandbox.block[0] + MOCK; guarded([&] { g_base[sandbox.block[0] + (mock >> 3) + 2524] = 0; }); }
    guarded([] { std::memset(g_base, 0, 0x2000); });          // a null pointer led there
    guarded(clearEndsOfMemory);   // and a small negative one here
    resetGlobals(true);
    if (keep) whatWasLeft.push_back({sandbox.afterGame, made::afterGame, outsideAfterGame, globalsAfterGame, sandbox.block[0]});
    resetFirstTimeFlags();
    for (const Outside& saved : pointedAt)
        guarded([&] { if (std::memcmp(g_base + saved.address, saved.bytes.data(), REACH)) std::memcpy(g_base + saved.address, saved.bytes.data(), REACH); });
    // last: a garbage pointer may have led to one of these, and what it led to was just put back
    for (BigArgument& big : bigArguments) if (big.address) std::memcpy(ptr(big.address), big.initial.data(), big.initial.size());
}

uint32_t currentStackLow = 0, currentStackHigh = 0;

namespace {
uint32_t word(const uint8_t* at) { uint32_t v; std::memcpy(&v, at, 4); return __builtin_bswap32(v); }

// an address on the stack that was read from one byte beside it (from a text the test did not fill), or a field of what lies there
bool besideTheStack(uint32_t v) {
    constexpr uint32_t FIELDS = 0x400;
    return v >= currentStackLow >> 8 && v < (currentStackHigh >> 8) + FIELDS || v >= currentStackLow << 8 && v < (currentStackHigh << 8) + FIELDS;
}

bool alike(uint32_t a, uint32_t b) {
    if (a == b || besideTheStack(a) && besideTheStack(b)) return true;
    // two allocations the code made for itself can't have the same address: the same size will do
    // (an address in the game's heap region, 0x60000000 up: the object may be live or freed by now, so only the region is compared)
    // With calls mocked nothing is allocated but by the test itself, at the same places for both: only the stack differs. The bits
    // of a decimal number from 2 up look like such an address, so everything else has to be equal.
    auto onStack = [](uint32_t v) { return v >= currentStackLow && v < currentStackHigh; };
    if (callsAreMocked ? onStack(a) && onStack(b) : a >= 0x40000000 && a < 0x80000000 && b >= 0x40000000 && b < 0x80000000) return true;
    // the high word of a double that is not a number: which NaN comes out depends on operand order
    // (and a float's, of which the sign and the payload differ too)
    auto notANumber = [](uint32_t v) { return (v & 0x7F800000) == 0x7F800000 && v & 0x007FFFFF; };
    return notANumber(a) && notANumber(b);
}
}

bool sameResult(const Sandbox& sandbox, uint64_t game, uint64_t rewrite, size_t bytes) {
    const uint32_t a = uint32_t(game), b = uint32_t(rewrite), block = sandbox.block[0];
    auto onStack = [](uint32_t v) { return v >= currentStackLow && v < currentStackHigh; };
    if (bytes == 8 && game >> 32 == JUNK) return a == b;
    if (bytes != 4) return false;
    return onStack(a) && onStack(b) || a >= block && a < block + BLOCK && b == (a & 0xFF);
}

void leaveOutWhatVaries(Sandbox& sandbox, const std::vector<uint8_t>& first) {          // afterGame holds what the rewrite left, the sandbox what the game's second run did
    uint8_t* second = ptr(sandbox.block[0]);
    leaveOutVarying = true;
    if (first.size() < BLOCK || sandbox.afterGame.size() < BLOCK) return;
    for (uint32_t o = 0; o < BLOCK; o += 4)
        if (!alike(word(first.data() + o), word(second + o))) std::memcpy(second + o, sandbox.afterGame.data() + o, 4);
}

// Memory that only a garbage pointer leads to: a stack address read from one byte beside it, which is another one for each version, or what
// is in a register that the caller did not pass.
bool reachedThroughLeftovers(uint32_t page) {
    constexpr uint32_t NOTHING_PASSED = 0xBAD00BAD, FIELDS = 0x1000;
    return besideTheStack(page) || besideTheStack(page + PAGE - 1) || page >= (NOTHING_PASSED & ~(PAGE - 1)) - FIELDS && page <= NOTHING_PASSED + FIELDS;
}

std::string firstDifference(const Sandbox& sandbox) {
    if (sandbox.afterGame.empty()) return "";
    lookAtCallersFrame();
    if (!callersFrameChanged.empty()) return callersFrameChanged;
    for (BigArgument& big : bigArguments)
        for (size_t o = 0; o + 4 <= big.afterGame.size(); o += 4) {
            uint32_t a = __builtin_bswap32(*reinterpret_cast<const uint32_t*>(big.afterGame.data() + o)), b = load32(big.address + uint32_t(o));
            if (a == b) continue;
            char text[160];
            std::snprintf(text, sizeof text, "big argument %d +0x%zX differs: 0x%08X in the game, 0x%08X in the rewrite", int(&big - bigArguments), o, a, b);
            return text;
        }
    const uint8_t* game = sandbox.afterGame.data();
    const uint8_t* rewrite = ptr(sandbox.block[0]);
    for (uint32_t o = 0; o < BLOCK; o += 4) {
        uint32_t a = word(game + o), b = word(rewrite + o);
        if (alike(a, b)) continue;
        char text[160];
        const char* where = o < OBJECT_SIZE ? "object" : o < SYNCHED ? "level" : o < ITEMS ? "synched table" : o < MOCK ? "synched value" : o < ARGUMENT ? "mock object" : "argument object";
        uint32_t at = o < OBJECT_SIZE ? o : o < SYNCHED ? o - LEVEL : o < ITEMS ? o - SYNCHED : o < MOCK ? o - ITEMS : o < ARGUMENT ? o - MOCK : o - ARGUMENT;
        std::snprintf(text, sizeof text, "%s +0x%X differs: 0x%08X in the game, 0x%08X in the rewrite", where, at, a, b);
        if (getenv("MCX_HARNESS_DEBUG") && o < sandbox.initial.size()) log("harness: block +0x%X started as 0x%08X", o, word(sandbox.initial.data() + o));
        return text;
    }
    // the objects the code made
    if (callsAreMocked && !made::afterGame.empty()) for (uint32_t o = 0; o < made::mostUsed; o += 4) {
        uint32_t a = word(made::afterGame.data() + o), b = load32(made::at + o);
        if (alike(a, b) || leaveOutVarying && !alike(word(made::afterGameBefore.data() + o), b)) continue;
        char text[160];
        std::snprintf(text, sizeof text, "an object it made, at +0x%X of them all, differs: 0x%08X in the game, 0x%08X in the rewrite", o, a, b);
        return text;
    }
    // everything else, as far as it was watched
    if (undo::wanted && callsAreMocked) {
        const std::map<uint32_t, Page> now = undo::changedPages();
        std::set<uint32_t> pages;
        for (const auto& [page, content] : now) pages.insert(page);
        for (const auto& [page, content] : outsideAfterGame) pages.insert(page);
        for (uint32_t page : pages) {
            if (reachedThroughLeftovers(page) || page >= currentStackLow && page < currentStackHigh || page >= made::at && page < made::at + made::ROOM || page >= one::at && page < one::at + one::ROOM) continue;
            const std::map<uint32_t, Page>::const_iterator left = outsideAfterGame.find(page), mine = now.find(page), before = outsideAfterGameBefore.find(page);
            const uint8_t* expected = left != outsideAfterGame.end() ? left->second.after.data() : mine->second.before.data();
            const uint8_t* found = mine != now.end() ? mine->second.after.data() : left->second.before.data();
            const uint8_t* once = before != outsideAfterGameBefore.end() ? before->second.after.data() : mine != now.end() ? mine->second.before.data() : left->second.before.data();
            for (uint32_t o = 0; o < PAGE; o += 4) {
                uint32_t a = word(expected + o), b = word(found + o);
                if (alike(a, b) || leaveOutVarying && !alike(word(once + o), b)) continue;
                char text[160];
                std::snprintf(text, sizeof text, "memory at 0x%08X differs: 0x%08X in the game, 0x%08X in the rewrite", page + o, a, b);
                return text;
            }
        }
    }
    for (uint32_t page = GLOBALS; page < GLOBALS_END; page += PAGE) {
        auto changed = globalsAfterGame.find(page);
        const uint8_t* expected = changed == globalsAfterGame.end() ? globalsAtStart.data() + (page - GLOBALS) : changed->second.data();
        if (!std::memcmp(ptr(page), expected, PAGE)) continue;
        for (uint32_t o = 0; o < PAGE; o += 4) {
            uint32_t a = word(expected + o), b = word(ptr(page) + o);
            // the pointers in a list the game fills once were there before the test: they have to be the same ones
            bool exact = false;
            for (const FilledOnce& f : filledOnce()) exact |= page + o >= f.address && page + o < f.address + f.bytes;
            if (exact ? a == b : alike(a, b)) continue;
            // the first-time flags are cleared for each run after the copy is put back
            bool firstTimeFlag = false;
            for (uint32_t flag : firstTimeFlags) firstTimeFlag |= flag == page + o;
            if (firstTimeFlag && changed == globalsAfterGame.end()) continue;
            char text[160];
            std::snprintf(text, sizeof text, "the game's global 0x%08X differs: 0x%08X in the game, 0x%08X in the rewrite", page + o, a, b);
            return text;
        }
    }
    return "";
}

std::string differences(const Sandbox& sandbox) {
    const std::string found = firstDifference(sandbox);
    if (!found.empty() && !callsAreMocked && whatWasLeft.size() == 1) {          // what the rewrite left, for the check for leftovers
        Left rewrite;
        rewrite.at = sandbox.block[0];
        rewrite.block.assign(ptr(sandbox.block[0]), ptr(sandbox.block[0]) + BLOCK);
        for (uint32_t page = GLOBALS; page < GLOBALS_END; page += PAGE)
            if (std::memcmp(ptr(page), globalsAtStart.data() + (page - GLOBALS), PAGE)) rewrite.globals[page].assign(ptr(page), ptr(page) + PAGE);
        whatWasLeft.push_back(std::move(rewrite));
    }
    return found;
}

bool guarded(const std::function<void()>& f) {
    sigjmp_buf jump;
    const uint32_t rounding = _mm_getcsr();          // the game's code may have changed how numbers are computed when it is stopped
    __jmp_buf_tag* const outer = guard;          // memory is looked at under a guard of its own while a run goes on
    if (sigsetjmp(jump, 1)) { _mm_setcsr(rounding); guard = outer; if (mock == &junkAtEntry) mock = nullptr; if (!outer) undo::letGo(); return false; }
    guard = jump;
    if (!outer && undo::realRunsFor) undo::watchRealRun();
    const bool junk = junkAtEntry && !mock;
    if (junk) mock = &junkAtEntry;
    f();
    if (junk && mock == &junkAtEntry) mock = nullptr;
    guard = outer;
    if (!outer) undo::letGo();
    return true;
}

// ---- mocking: calls out of the method under test are recorded and answered with canned values ----

struct Call {
    uint32_t function = 0;
    uint64_t r[8] = {};
    uint64_t f[FLOAT_ARGUMENTS] = {};
    std::string text;                      // for a string constructor: the characters it was given
    uint8_t width[8] = {4, 4, 4, 4, 4, 4, 4, 4};     // 1, 2, 4 or 8 bytes
    struct Seen { int argument; uint32_t word, value; };
    std::vector<Seen> seen;               // what the callee looks at where its arguments point into the stack
    bool computed[COMPUTED_NUMBERS] = {};    // f1 to f3 were changed since the call before: the code computed them, and it does that only for a call
    uint32_t from = 0;                       // where the caller goes on afterwards
    int integers = -1, floats = -1;        // which integer registers (a bit mask) and how many float registers the caller passed (known for the rewrite only)
};

struct MockRun::Impl {
    uint32_t entry = 0; bool entered = false; uint64_t seed = 0;
    uint32_t block = 0, object = 0, stackLow = 0, stackHigh = 0;
    int number = 0;
    uint64_t whole = 0, decimal = 0;          // r3 and f1 at the end
    uint64_t numbersBefore[COMPUTED_NUMBERS] = {};      // f1 to f3 as the last call left them
    bool ranForReal = false;              // a function ran since then that is not answered here, and may have left anything in them
    void rememberNumbers(const PPCContext& ctx) { ranForReal = false; numbersBefore[0] = ctx.f1.u64; numbersBefore[1] = ctx.f2.u64; numbersBefore[2] = ctx.f3.u64; }
    std::vector<Call> calls;
    // Calls of functions that are not answered but run: what they were given. A function that ignores an argument would never show that it is
    // wrong, though another class's version of the same method uses it.
    struct Passed { uint32_t function; bool virtually; uint64_t r[8], f[FLOAT_ARGUMENTS]; uint8_t width[8]; int integers, floats; };
    std::vector<Passed> passed;
    uint64_t kept[18] = {};               // r14 to r31 when the run began: every function gives them back as they were
};
void registersToKeep(uint64_t (&kept)[18], const PPCContext& c = abi::require()) {
    const PPCRegister* all[] = {&c.r14, &c.r15, &c.r16, &c.r17, &c.r18, &c.r19, &c.r20, &c.r21, &c.r22, &c.r23, &c.r24, &c.r25, &c.r26, &c.r27, &c.r28, &c.r29, &c.r30, &c.r31};
    for (int i = 0; i < 18; i++) kept[i] = all[i]->u64;
}
bool calledVirtually = false;          // by the game's code, just now

std::set<uint32_t>& transparent() { static std::set<uint32_t> s; return s; }
thread_local void* mock = nullptr;

// Methods that put objects into a list of their own on the stack and then walk through it: when adding is only answered, the list begins and ends
// at made-up addresses and the walk goes through the whole memory, the stack included. There, adding to the list runs for real.
uint32_t methodUnderTest = 0;
bool runsHere(uint32_t called) {
    constexpr uint32_t STAIR_BLOCK_CLIP = 0x8257B348;
    // adding a pointer, making room for it, and what those two call: getting memory and moving what is in the list
    constexpr uint32_t ADDING_TO_A_LIST[] = {0x827D37D8, 0x827D31E8, 0x827D2CA0, 0x82776808, 0x82B8EDE0};
    return methodUnderTest == STAIR_BLOCK_CLIP && std::find(std::begin(ADDING_TO_A_LIST), std::end(ADDING_TO_A_LIST), called) != std::end(ADDING_TO_A_LIST);
}


MockRun::MockRun(uint32_t entry, bool entered, const Sandbox& sandbox, int copy, uint64_t seed) : impl(new Impl) {
    if (entry) methodUnderTest = entry;          // the rewrite, which runs next, comes without one
    impl->entry = entry; impl->entered = entered; impl->seed = seed;
    impl->block = sandbox.block[copy]; impl->object = sandbox.block[copy] + MOCK;
    impl->stackLow = currentStackLow; impl->stackHigh = currentStackHigh;
    impl->number = runsMade++;
}
// The runs of the test that ended last, in the order in which they were made: the game's code first, then the rewrite.
std::vector<MockRun::Impl> endedRuns;
int runsMade = 0;
bool junkAtEntry = false;
bool otherLeftovers = false;          // give the game's code another stack and other upper halves this time
constexpr uint32_t OTHER_STACK = 0x4D0,          // not a multiple of 0x100: a value made of the last byte of a stack address changes too
                    OTHER_HALVES = 0x3C96A1D7;
// A value can depend on the stack's address and still be the same on one other stack (the stack address by 12, say), so a second one is tried.
constexpr uint32_t OTHER_STACKS[] = {OTHER_STACK, 0x6A0};
uint32_t otherStack = OTHER_STACK;
uint32_t stackBefore = 0;             // while the game's code runs elsewhere on the stack: where it was
MockRun::~MockRun() {
    if (impl->number < 2) {
        if (endedRuns.size() < 2) endedRuns.resize(2);
        endedRuns[impl->number] = std::move(*impl);
    }
    delete impl;
}
// what each of the running functions keeps on the stack for its caller (see followSavedRegisters)
struct SavedRegisters { uint32_t stack; int first; uint64_t values[18]; };
std::vector<SavedRegisters> savedRegisters;
void MockRun::on() {
    made::used = 0;
    savedRegisters.clear();
    registersToKeep(impl->kept);
    if (undo::wanted) undo::watch(impl->block, BLOCK);
    mock = impl;
}
void MockRun::off() {
    // the game's code did not give its caller's registers back: made-up sizes made it write over its own frame, where they were kept
    if (impl->number == 0) { uint64_t now[18]; registersToKeep(now); gameWipedTheStack |= std::memcmp(now, impl->kept, sizeof now) != 0; }
    impl->whole = abi::require().r3.u64; impl->decimal = abi::require().f1.u64;
    if (stackBefore) { abi::require().r1.u32 = stackBefore; stackBefore = 0; }
    mock = nullptr; undo::letGo();
}
bool stoppedByTheTest(const MockRun& run) {
    if (!untilStopped || run.impl->calls.empty()) return false;          // without a call nothing was seen of it
    const std::string why = fatalText;
    return why == "harness: the code throws here" || why == "harness: the code starts another program here" || why == "harness: a loop that the canned answers never end";
}
bool mockingAvailable() {
#ifdef MCX_HARNESS_BUILD
    return true;
#else
    return false;
#endif
}
void registerTransparent(uint32_t address) { transparent().insert(address); }
std::set<uint32_t>& answeredFor() { static std::set<uint32_t> s; return s; }
void mockWhenCalled(uint32_t address) { answeredFor().insert(address); }

// What is known of the game's functions from their code (tools/harness/function_facts.py): those that leave their first argument
// in r3, or f1 as it was, for which a canned answer must do the same; and those that do not look at r3 at all.
enum class Fact : uint32_t { keepsFirst = 1, keepsNumber = 2, ignoresFirst = 4 };
constexpr uint32_t NOT_PASSED = 0xBAD00BAD;              // what mcx::abi::invoke() puts into the registers that a call does not pass
constexpr double NUMBER_NOT_PASSED = -7.77e33;
struct FunctionFacts { uint32_t address, facts, reads; int numbers; uint32_t words[8], writes[8]; uint64_t pieces[8][2]; };          // reads: a bit for each of r3-r10; numbers: how many of f1-f13; words: which it reads through each of r3-r10, a bit for each; writes: the same; pieces: the single bytes it writes, a bit for each
constexpr FunctionFacts FUNCTION_FACTS[] = {          // in the order of their addresses
#if __has_include("function_facts.inc")
#include "function_facts.inc"
#endif
    {0xFFFFFFFF, 0}};
const FunctionFacts* factsOf(uint32_t address) {
    const FunctionFacts* found = std::lower_bound(std::begin(FUNCTION_FACTS), std::end(FUNCTION_FACTS), address,
                                                  [](const FunctionFacts& f, uint32_t wanted) { return f.address < wanted; });
    return found != std::end(FUNCTION_FACTS) && found->address == address ? found : nullptr;
}
bool known(uint32_t address, Fact fact) {
    const FunctionFacts* found = factsOf(address);
    return found && found->facts & uint32_t(fact);
}

// Calls before which the game's code put a number into f1, f2 or f3 (a bit for each): elsewhere what is in them is left over.
struct NumbersPassed { uint32_t from, numbers; };
constexpr NumbersPassed NUMBERS_PASSED[] = {          // in the order of the addresses
#if __has_include("numbers_passed.inc")
#include "numbers_passed.inc"
#endif
    {0xFFFFFFFF, 0}};
bool passes(uint32_t from, int number) {
    const NumbersPassed* found = std::lower_bound(std::begin(NUMBERS_PASSED), std::end(NUMBERS_PASSED), from,
                                                    [](const NumbersPassed& l, uint32_t wanted) { return l.from < wanted; });
    return found != std::end(NUMBERS_PASSED) && found->from == from && found->numbers >> number & 1;
}

bool answer(PPCContext& ctx, uint32_t address);

// Every function of the game gives r14 to r31 back as it got them: a helper puts them on the stack at its start, another takes them back at its
// end. When a made-up pointer leads into the stack, a write through it can change them there, and the caller goes on with wrong values. What the
// two versions do from then on says nothing, as their stacks are laid out differently.
void followSavedRegisters(const char* function, const PPCContext& ctx, bool gamesCode) {
    constexpr char SAVES[] = "__imp____savegprlr_", RESTORES[] = "__imp____restgprlr_";
    constexpr int LAST = 31, FIRST = 14;
    constexpr uint32_t LAST_ONE_BELOW = 16;          // r31 lies there below the stack pointer, the others below it
    const bool saves = !std::strncmp(function, SAVES, sizeof SAVES - 1);
    if (!saves && std::strncmp(function, RESTORES, sizeof RESTORES - 1)) return;
    while (!savedRegisters.empty() && (saves ? savedRegisters.back().stack <= ctx.r1.u32 : savedRegisters.back().stack < ctx.r1.u32)) savedRegisters.pop_back();
    if (saves) {
        SavedRegisters s{ctx.r1.u32, atoi(function + sizeof SAVES - 1)};
        registersToKeep(s.values, ctx);          // the calls of the game's code work on a context of their own
        savedRegisters.push_back(s);
        return;
    }
    if (savedRegisters.empty() || savedRegisters.back().stack != ctx.r1.u32) return;
    const SavedRegisters& s = savedRegisters.back();
    for (int r = s.first; r <= LAST && gamesCode; r++) {
        const uint64_t now = load64(ctx.r1.u32 - LAST_ONE_BELOW - 8 * (LAST - r));
        if (now == s.values[r - FIRST]) continue;
        gameWipedTheStack = true;
        if (getenv("MCX_HARNESS_DEBUG")) log("harness: r%d, which %s keeps at %08X, was %016llX and is %016llX", r, function, ctx.r1.u32 - LAST_ONE_BELOW - 8 * (LAST - r), (unsigned long long)s.values[r - FIRST], (unsigned long long)now);
    }
    savedRegisters.pop_back();
}

bool mockCall(const char* function, PPCContext& ctx, uint8_t*) {
    if (std::strncmp(function, "__imp__sub_", 11)) {       // the recompiler's own helpers (register save and restore) are not game functions
        if (mock != &junkAtEntry) followSavedRegisters(function, ctx, static_cast<MockRun::Impl*>(mock)->number == 0);
        return false;
    }
    if (mock == &junkAtEntry) {
        if (junkAtEntry) { junkAtEntry = false; leaveJunk(ctx); }
        else fillDeadStack(ctx, JUNK_BELOW_A_CALL);
        return false;
    }
    if (otherLeftovers && stackBefore) fillDeadStack(ctx, JUNK_BELOW_A_CALL);
    MockRun::Impl& m = *static_cast<MockRun::Impl*>(mock);
    uint32_t address = uint32_t(strtoul(strrchr(function, '_') + 1, nullptr, 16));
    // MCX_HARNESS_WATCH=<offset>: with MCX_HARNESS_TRACE, what is at that offset from the stack pointer at each call
    static const char* const watched = getenv("MCX_HARNESS_WATCH");
    if (watched && getenv("MCX_HARNESS_TRACE")) log("harness: call of %s from %08X, r1 %08X: %016llX there; r3 %08X r4 %08X, kept r29 %08X r30 %08X r31 %08X", function, uint32_t(ctx.lr), ctx.r1.u32, (unsigned long long)load64(ctx.r1.u32 + uint32_t(strtoul(watched, nullptr, 0))), ctx.r3.u32, ctx.r4.u32, ctx.r29.u32, ctx.r30.u32, ctx.r31.u32);
    // a rewritten method: it runs for real, and what it calls is called by the game's code, with no known arguments
    // the fixtures' do-nothing virtual function returns nothing, so a caller expecting a number would read whatever
    // the last call left behind, which is not the same on the two sides
    if (address == noop) ctx.f1.f64 = 0;
    bool isEntry = !m.entered && address == m.entry;
    if (isEntry) m.rememberNumbers(ctx);
    if (transparent().count(address) && (isEntry || !answeredFor().count(address)) || !isEntry && runsHere(address)) {
        if (isEntry) m.entered = true; else m.ranForReal = true;
        if (isEntry && otherLeftovers && m.number == 0 && !stackBefore) {
            constexpr uint32_t CALLERS_FRAME = 0x100;
            stackBefore = ctx.r1.u32;
            ctx.r1.u32 -= otherStack;
            std::memcpy(g_base + ctx.r1.u32, g_base + stackBefore, CALLERS_FRAME);
            leaveJunk(ctx);
            for (PPCRegister* r : {&ctx.r3, &ctx.r4, &ctx.r5, &ctx.r6, &ctx.r7, &ctx.r8, &ctx.r9, &ctx.r10})
                if (r->u64 >> 32 == JUNK) r->u64 = uint64_t(OTHER_HALVES) << 32 | r->u32;
        }
        if (!isEntry) {
            keepGenerator(m.block, address, ctx.r3.u32);
            constexpr size_t MOST_PASSED = 20000;
            if (m.passed.size() < MOST_PASSED) {
                MockRun::Impl::Passed p{address, calledVirtually};
                const PPCRegister* gpr[8] = {&ctx.r3, &ctx.r4, &ctx.r5, &ctx.r6, &ctx.r7, &ctx.r8, &ctx.r9, &ctx.r10};
                for (int i = 0; i < 8; i++) p.r[i] = gpr[i]->u64;
                const PPCRegister* fpr[FLOAT_ARGUMENTS] = {&ctx.f1, &ctx.f2, &ctx.f3, &ctx.f4, &ctx.f5, &ctx.f6, &ctx.f7, &ctx.f8, &ctx.f9, &ctx.f10, &ctx.f11, &ctx.f12, &ctx.f13};
                for (int i = 0; i < FLOAT_ARGUMENTS; i++) p.f[i] = fpr[i]->u64;
                p.integers = abi::lastCallIntegers; p.floats = abi::lastCallFloats;
                std::memcpy(p.width, abi::lastCallWidth, 8);
                m.passed.push_back(p);
            }
        }
        calledVirtually = false;
        abi::lastCallIntegers = abi::lastCallFloats = -1; return false; }
    calledVirtually = false;
    if (!m.entered && address == m.entry) { m.entered = true; abi::lastCallIntegers = abi::lastCallFloats = -1; return false; }
    return answer(ctx, address);
}

constexpr uint32_t MEMORY_COPY = 0x82B8E8B0, SPRITE_FROM_CORNERS = 0x829C83E0, SPRITE_FROM_INDEX = 0x829C8990, SPRITE_BYTES = 24;

constexpr uint32_t SAME_TYPE = 0x82B8E4B8;          // std::type_info's operator==

bool answer(PPCContext& ctx, uint32_t address) {
    MockRun::Impl& m = *static_cast<MockRun::Impl*>(mock);
    // Parts of building and freeing a string: answered without counting, since the game inlines them in different
    // ways (and frees only long strings, which it reads from memory a mocked constructor never filled).
    if (address == WCSLEN || address == STRING_TIDY || address == OPERATOR_DELETE) { ctx.r3.u64 = 0; return true; }
    // Whether two types are the same: a made-up answer could be "no" for a type and itself, and one with other bits set than the lowest is
    // "yes" to code that looks at the whole word and "no" to code that looks at the last byte.
    if (address == SAME_TYPE) { ctx.r3.u64 = ctx.r3.u32 == ctx.r4.u32; return true; }
    // nothing after a throw is meaningful (0x821E0018 builds a bad_weak_ptr just before the game throws it)
    if (address == THROWS_OUT_OF_RANGE || address == 0x821E0018) fatal("harness: the code throws here");
    // nor after the console was told to start another program: that never returns, and the game's code has no way on from there
    if (address == 0x82B5EF98) fatal("harness: the code starts another program here");
    // A structure passed by value: the game's code copies it onto its own stack, where the next call's arguments lie; the rewrite
    // passes it. The copy is part of that call, so it is made and not counted.
    constexpr uint32_t OWN_ARGUMENTS = 0x400;
    if (address == MEMORY_COPY && ctx.r3.u32 >= ctx.r1.u32 && ctx.r3.u32 < ctx.r1.u32 + OWN_ARGUMENTS && ctx.r5.u32 <= OWN_ARGUMENTS) {
        const uint32_t to = ctx.r3.u32, from = ctx.r4.u32, size = ctx.r5.u32;
        for (uint32_t i = 0; i < size; i++) store8(to + i, load8(from + i));
        return true;
    }
    static const size_t mostCalls = getenv("MCX_HARNESS_CALLS") ? std::strtoul(getenv("MCX_HARNESS_CALLS"), nullptr, 0) : 4000;
    if (m.calls.size() > (untilStopped ? CALLS_UNTIL_STOPPED : mostCalls)) fatal("harness: a loop that the canned answers never end");
    Call c;
    c.function = address;
    c.from = uint32_t(ctx.lr);
    // however the compiler built a string from characters (the constructor, or wcslen and assign inline),
    // it counts as one event: a string made from this text
    if (address == STRING_ASSIGN || address == STRING_ASSIGN_CSTR) c.function = STRING_CONSTRUCTOR;
    const PPCRegister* gpr[8] = {&ctx.r3, &ctx.r4, &ctx.r5, &ctx.r6, &ctx.r7, &ctx.r8, &ctx.r9, &ctx.r10};
    for (int i = 0; i < 8; i++) c.r[i] = gpr[i]->u64;
    const PPCRegister* fpr[FLOAT_ARGUMENTS] = {&ctx.f1, &ctx.f2, &ctx.f3, &ctx.f4, &ctx.f5, &ctx.f6, &ctx.f7, &ctx.f8, &ctx.f9, &ctx.f10, &ctx.f11, &ctx.f12, &ctx.f13};
    for (int i = 0; i < FLOAT_ARGUMENTS; i++) c.f[i] = fpr[i]->u64;
    for (int i = 0; i < COMPUTED_NUMBERS; i++) c.computed[i] = !m.ranForReal && c.f[i] != m.numbersBefore[i];
    if (c.function == STRING_CONSTRUCTOR) {    // (string, characters, ...): keep what it was given
        for (uint32_t at = c.r[1]; c.text.size() < 256; at += 2) {
            uint16_t ch = load16(at);
            if (!ch) break;
            c.text += ch < 128 ? char(ch) : '?';
        }
    }
    // what lies on the stack where an argument points, as far as the callee looks at it
    if (const FunctionFacts* callee = factsOf(address))
        for (int i = 0; i < 8; i++) {
            const uint32_t at = uint32_t(c.r[i]);
            if (!callee->words[i] || at < m.stackLow || at >= m.stackHigh - 32 * 4) continue;
            for (uint32_t w = 0; w < 32; w++) if (callee->words[i] >> w & 1) c.seen.push_back({i, w, load32(at + 4 * w)});
        }
    c.integers = abi::lastCallIntegers; c.floats = abi::lastCallFloats;
    if (c.integers >= 0) std::memcpy(c.width, abi::lastCallWidth, 8);
    abi::lastCallIntegers = abi::lastCallFloats = -1;
    // the canned answer depends on the seed, the position and the callee: the same for the game's code and the rewrite
    // (a garbage pointer can lead to a call of a place on the stack, or of a piece of such an address, which is another one for each:
    // what is no function gets the same answers, whatever its address; that the addresses differ still shows in the lists of calls)
    constexpr uint32_t CODE = 0x82000000, METHODS_END = NO_FUNCTIONS + 0x1000;
    const bool isFunction = address >= CODE && address < GLOBALS || address >= NO_FUNCTIONS && address < METHODS_END;
    const uint32_t called = isFunction ? address : 0;
    uint64_t h = (m.seed ^ (m.calls.size() * 0x9E3779B97F4A7C15ull) ^ called) * 0xBF58476D1CE4E5B9ull;
    h ^= h >> 31;
    // A first argument that points into the stack is probably a result the callee fills in (a shared_ptr, a string):
    // give it a value, the same one for both sides, instead of whatever the stack held.
    // the app singleton, and math on floating-point registers only: whatever r3 holds is left over from the call before
    constexpr uint32_t CURRENT_RENDER_STATE = 0x82A09F08;
    bool noArguments = address == CURRENT_RENDER_STATE;
    for (uint32_t f : {0x828FDC00u, 0x82458448u, 0x824582E8u, 0x82458350u, 0x82B8EFB0u, 0x82B8F0E0u, 0x82B8F1C0u, 0x82B8F2A0u})
        noArguments = noArguments || address == f;
    noArguments = noArguments || known(address, Fact::ignoresFirst);          // it cannot fill in what it does not look at
    if (!noArguments && ctx.r3.u32 >= m.stackLow && ctx.r3.u32 < m.stackHigh) {
        store32(ctx.r3.u32, 0);
        store32(ctx.r3.u32 + 4, (h >> 32) & 1 ? m.object : 0);
    }
    // the same for everything else the callee writes through its arguments: the values depend on the place, so that a caller that
    // looks for them in the wrong one shows
    // (opening a screen fills in a record of another size for each screen: all of them together are more than the caller has room for)
    constexpr uint32_t OPEN_SCREEN = 0x827D2370;
    if (const FunctionFacts* callee = address == OPEN_SCREEN ? nullptr : factsOf(address)) for (int i = 0; i < 8; i++) {
        const uint32_t at = uint32_t(c.r[i]);
        if (!callee->writes[i] || at < m.stackLow || at >= m.stackHigh - 32 * 4) continue;
        for (uint32_t w = i ? 0 : 2; w < 32; w++) if (callee->writes[i] >> w & 1) {
            const uint32_t kind = uint32_t(h >> (w + i) % 32) & 3;
            store32(at + 4 * w, kind == 0 ? 0 : kind == 3 ? m.object : w + 1);
            if (getenv("MCX_HARNESS_TRACE")) log("harness: %08X fills in word %u of argument %d, at %08X (r1 %08X): %08X", address, w, i + 1, at + 4 * w, ctx.r1.u32, load32(at + 4 * w));
        }
    }
    // and the bytes it writes one or two at a time, a flag in a record: 0 or 1, in the last byte of two
    if (const FunctionFacts* callee = address == OPEN_SCREEN ? nullptr : factsOf(address)) for (int i = 0; i < 8; i++) {
        constexpr uint32_t WORDS = 32, HALF = 64;
        const uint32_t at = uint32_t(c.r[i]);
        const uint64_t* pieces = callee->pieces[i];
        if (!pieces[0] && !pieces[1] || at < m.stackLow || at >= m.stackHigh - WORDS * 4) continue;
        for (uint32_t o = i ? 0 : 8; o < WORDS * 4; o++) {
            if (!(pieces[o / HALF] >> o % HALF & 1) || callee->writes[i] >> o / 4 & 1) continue;
            const bool firstOfTwo = o % 2 == 0 && o + 1 < WORDS * 4 && pieces[(o + 1) / HALF] >> (o + 1) % HALF & 1;
            store8(at + o, firstOfTwo ? 0 : h >> (o + i) % 61 & 1);
        }
    }
    // the place of a sprite: six numbers its maker fills in
    if (address == SPRITE_FROM_CORNERS || address == SPRITE_FROM_INDEX) for (uint32_t i = 0; i < SPRITE_BYTES; i += 4) store32(ctx.r3.u32 + i, 0);
    constexpr uint32_t OPERATOR_NEW = 0x82AE5180, OPERATOR_NEW_ARRAY = 0x82AE5F00;
    const uint32_t bytes = uint32_t(c.r[0]);
    if ((address == OPERATOR_NEW || address == OPERATOR_NEW_ARRAY) && bytes <= made::LARGEST && made::used + bytes + made::GAP <= made::ROOM && (h & 7)) {
        ctx.r3.u64 = made::at + made::used;          // and now and then none, below: the code asks for that
        made::used += (bytes + made::GAP + 15) & ~15u;
        made::mostUsed = std::max(made::mostUsed, made::used);
    } else if (c.function == STRING_CONSTRUCTOR) {
        ctx.r3.u64 = uint32_t(c.r[0]);          // it returns the string it made, and so does assigning one
    } else if (!known(address, Fact::keepsFirst)) switch (h & 3) {
        case 0: ctx.r3.u64 = 0; break;
        case 1: case 2: ctx.r3.u64 = one::at ? one::at + one::PLACE : 1; break;       // 0 and 1 only: the callee may return a bool, which the game never sees as anything else
        default: ctx.r3.u64 = m.object; break;
    }
    if (shortLists && m.calls.size() > CALLS_BEFORE_ENDING && !known(address, Fact::keepsFirst) && c.function != STRING_CONSTRUCTOR)
        ctx.r3.u64 = ENDING_ANSWERS[m.calls.size() % std::size(ENDING_ANSWERS)];
    if (address == CURRENT_RENDER_STATE) ctx.r3.u64 = m.object;          // there always is one, and vectors are read from it: never 0 or 1
    // the upper half too: whoever keeps all 64 bits has to be given them by the rewrite as well
    if (!known(address, Fact::keepsFirst) && c.function != STRING_CONSTRUCTOR) ctx.r3.u64 |= (h | 1) << 32;
    if (!known(address, Fact::keepsNumber)) ctx.f1.f64 = double(float((h >> 16) % 2000) / 100.0f - 10.0f);
    if (getenv("MCX_HARNESS_TRACE")) {
        // memory to follow: MCX_HARNESS_FOLLOW=<address>, its word is shown whenever it is another one than at the call before
        static const char* followed = getenv("MCX_HARNESS_FOLLOW");
        static const uint32_t follow = followed ? uint32_t(std::strtoul(followed, nullptr, 16)) : 0;
        static uint32_t last = 0;
        uint32_t now = last;
        if (follow && guarded([&] { now = load32(follow); }) && now != last) { log("harness: before call #%zu %08X holds %08X, not %08X; r1 %08X", m.calls.size(), follow, now, last, ctx.r1.u32); last = now; }
        // where the caller's frame is written to: seen at the first call after it
        static uint32_t reported = UINT32_MAX;
        const uint32_t frame = m.stackHigh - (0x100 - CALLERS_OWN);
        if (m.calls.size() < 2) reported = UINT32_MAX;
        for (uint32_t o = 0; o < CALLERS_END - CALLERS_OWN && reported == UINT32_MAX; o++)
            if (g_base[frame + o] != UNTOUCHED) { reported = o; log("harness: before call #%zu the caller's frame was written to, at %08X (+%u): %08X; r1 %08X", m.calls.size(), frame + o, CALLERS_OWN + o, load32((frame + o) & ~3u), ctx.r1.u32); }
    }
    if (getenv("MCX_HARNESS_TRACE")) log("harness: mock #%zu addr=%08X r3 now=%llX f1 now=%g  (in r3=%llX r4=%llX) mem[r3+1528]=%08X mem[r3+248]=%08X", m.calls.size(), address, (unsigned long long)ctx.r3.u64, ctx.f1.f64, (unsigned long long)c.r[0], (unsigned long long)c.r[1], load32(c.r[0] + 1528), load32(c.r[0] + 248));
    // a called function may leave anything in the registers that arguments are passed in: who passes on what is left there passes nothing
    if (otherLeftovers && stackBefore) {
        for (PPCRegister* r : {&ctx.r4, &ctx.r5, &ctx.r6, &ctx.r7, &ctx.r8, &ctx.r9, &ctx.r10}) r->u64 = junkObject;
        for (PPCRegister* f : {&ctx.f2, &ctx.f3, &ctx.f4, &ctx.f5, &ctx.f6, &ctx.f7, &ctx.f8, &ctx.f9, &ctx.f10, &ctx.f11, &ctx.f12, &ctx.f13}) f->f64 = JUNK_NUMBER;
    }
    m.calls.push_back(c);
    m.rememberNumbers(ctx);
    return true;
}

// Compares at most the first `atMost` calls; `parted` becomes the number of calls up to which the two agree.
std::string compareRuns(const MockRun::Impl& game, const MockRun::Impl& rewrite, const MockRun::Impl* gameBefore, size_t atMost = SIZE_MAX, size_t* parted = nullptr) {
    // Freeing a string is left out: the game's inlined destructor only calls these for a long string, and
    // reads that from memory a mocked constructor never filled.
    auto relevant = [](const std::vector<Call>& all) {
        std::vector<Call> out;
        for (const Call& c : all) if (c.function != STRING_TIDY && c.function != OPERATOR_DELETE) out.push_back(c);
        return out;
    };
    std::vector<Call> a = relevant(game.calls), b = relevant(rewrite.calls);
    if (a.size() > atMost) a.resize(atMost);
    if (b.size() > atMost) b.resize(atMost);
    if (parted) *parted = 0;
    const std::vector<Call> before = gameBefore ? relevant(gameBefore->calls) : a;
    // Whether two runs of the game's code pass something else, not just the same thing in another place: the second run may have its object
    // and its stack elsewhere, and other leftovers in the upper halves. An argument that only moves is compared as any other.
    const MockRun::Impl& earlier = gameBefore ? *gameBefore : game;
    auto variesWord = [&](uint32_t was, uint32_t is) {
        if (was == is) return false;
        if (was >= earlier.block && was < earlier.block + BLOCK && is >= game.block && is < game.block + BLOCK) return was - earlier.block != is - game.block;
        return !(was >= earlier.stackLow && was < earlier.stackHigh && is >= game.stackLow && is < game.stackHigh);
    };
    auto variesValue = [&](uint64_t was, uint64_t is, int width) {
        auto leftOver = [](uint64_t v) { return v >> 32 == JUNK || v >> 32 == OTHER_HALVES; };
        return variesWord(uint32_t(was), uint32_t(is)) || width == 8 && was >> 32 != is >> 32 && !(leftOver(was) && leftOver(is));
    };
    auto varies = [&](size_t i, int k) { return i < before.size() && before[i].function == a[i].function && variesValue(before[i].r[k], a[i].r[k], b[i].width[k]); };
    auto name = [](uint32_t f) { char t[16]; std::snprintf(t, sizeof t, "0x%08X", f); return std::string(t); };
    auto onTheStack = [&](uint32_t f) { return f >= game.stackLow && f < game.stackHigh; };
    bool partsAtAFunction = false;
    for (size_t i = 0; i < std::min(a.size(), b.size()); i++) if (a[i].function != b[i].function) { partsAtAFunction = true; break; }
    if (getenv("MCX_HARNESS_DEBUG") && (a.size() != b.size() || partsAtAFunction || getenv("MCX_HARNESS_ALL"))) {      // both sequences, for working out where they part
        std::string g, r;
        for (const Call& c : a) g += " " + name(c.function);
        for (const Call& c : b) r += " " + name(c.function);
        log("harness: calls, game:   %s", g.c_str());
        log("harness: calls, rewrite:%s", r.c_str());
    }
    // a pointer into the object's own block compares by position; a pointer into the stack just as a stack object
    std::function<bool(uint64_t, uint64_t, int)> same = [&](uint64_t x64, uint64_t y64, int width) {
        if (width == 8 && x64 >> 32 == JUNK) return same(uint32_t(x64), uint32_t(y64), 4);          // the upper half is left over from what the test passed
        if (width == 8) return x64 == y64 || same(x64 >> 32, y64 >> 32, 4) && same(uint32_t(x64), uint32_t(y64), 4);          // a structure of two words (a list and its length), or a number
        uint32_t x = uint32_t(x64), y = uint32_t(y64);
        if (x == y) return true;
        uint32_t bx = game.block, by = rewrite.block;
        if (x >= bx && x < bx + BLOCK && y >= by && y < by + BLOCK) return x - bx == y - by;
        auto stack = [&](uint32_t v) { return v >= game.stackLow && v < game.stackHigh; };
        // the same address on the stack, read from one byte beside it (a text the test did not fill holds what was there)
        const uint32_t top = game.stackLow & 0xFF000000;
        return alike(x, y) && !(x >= 0x40000000 && x < 0x80000000) || stack(x) && stack(y) || stack(top | x >> 8) && stack(top | y >> 8) || besideTheStack(x) && besideTheStack(y);
    };
    size_t n = std::min(a.size(), b.size());
    for (size_t i = 0; i < n; i++) {
        if (parted) *parted = i;
        if (a[i].function != b[i].function && !(onTheStack(a[i].function) && onTheStack(b[i].function)))          // garbage taken for an object leads to the stack
            return "call " + std::to_string(i + 1) + ": the game's code called " + name(a[i].function) + ", the rewrite " + name(b[i].function);
        if (a[i].function == STRING_CONSTRUCTOR) {
            if (a[i].text != b[i].text) return "call " + std::to_string(i + 1) + ": the string is \"" + a[i].text + "\" in the game, \"" + b[i].text + "\" in the rewrite";
            continue;
        }
        // a call the rewrite made itself says which registers it passed; for one made by game code inside the rewrite only the first is compared
        // (and not when the callee ignores it, or there is none: a call through an empty slot of a made-up method table)
        bool firstMatters = b[i].function && !known(b[i].function, Fact::ignoresFirst);
        // where the called function's code is known, everything that it reads is compared
        const FunctionFacts* takes = b[i].integers < 0 ? factsOf(b[i].function) : nullptr;
        int mask = b[i].integers < 0 ? int(firstMatters) | (takes ? int(takes->reads) & ~1 : 0) : b[i].integers;
        // a register that the called function never looks at means nothing, whether or not the rewrite says that it passes something in it
        if (const FunctionFacts* known = factsOf(b[i].function)) mask &= int(known->reads) | (firstMatters ? 1 : 0);
        int floats = b[i].floats >= 0 ? std::min(b[i].floats, FLOAT_ARGUMENTS) : takes ? std::min(takes->numbers, FLOAT_ARGUMENTS) : 0;
        for (int k = 0; k < 8; k++) {
            if (!(mask >> k & 1) || varies(i, k)) continue;
            if (uint32_t(a[i].r[k]) == NOT_PASSED) continue;          // the game's own code leaves it out: nothing was in that register since the test began
            uint64_t keep = b[i].width[k] == 1 ? 0xFFull : b[i].width[k] == 2 ? 0xFFFFull : b[i].width[k] == 8 ? ~0ull : 0xFFFFFFFFull;      // the width the rewrite passed
            if (!same(a[i].r[k] & keep, b[i].r[k] & keep, b[i].width[k])) {
                if (getenv("MCX_HARNESS_DEBUG"))
                    for (size_t j = 0; j <= i; j++)
                        log("harness: call %zu: game %s(%llX, %llX, %llX)  rewrite %s(%llX, %llX, %llX)", j + 1, name(a[j].function).c_str(), (unsigned long long)a[j].r[0], (unsigned long long)a[j].r[1], (unsigned long long)a[j].r[2], name(b[j].function).c_str(), (unsigned long long)b[j].r[0], (unsigned long long)b[j].r[1], (unsigned long long)b[j].r[2]);
                char t[200]; std::snprintf(t, sizeof t, "call %zu to %s, argument %d: 0x%llX in the game, 0x%llX in the rewrite", i + 1, name(a[i].function).c_str(), k + 1, (unsigned long long)a[i].r[k], (unsigned long long)b[i].r[k]);
                return t;
            }
        }
        if (b[i].integers >= 0 && a[i].seen.size() == b[i].seen.size()) for (size_t s = 0; s < a[i].seen.size(); s++) {
            const Call::Seen &x = a[i].seen[s], &y = b[i].seen[s];
            const bool changes = i < before.size() && before[i].function == a[i].function && before[i].seen.size() == a[i].seen.size() && variesWord(before[i].seen[s].value, x.value);
            if (x.argument != y.argument || !(mask >> x.argument & 1) || changes || same(x.value, y.value, 4)) continue;
            char t[200]; std::snprintf(t, sizeof t, "call %zu to %s, what argument %d points at, +0x%X: 0x%X in the game, 0x%X in the rewrite", i + 1, name(a[i].function).c_str(), x.argument + 1, 4 * x.word, x.value, y.value);
            return t;
        }
        for (int k = 0; k < floats; k++) {
            if (a[i].f[k] != b[i].f[k] && !(i < before.size() && before[i].function == a[i].function && before[i].f[k] != a[i].f[k])) {
                double x, y; std::memcpy(&x, &a[i].f[k], 8); std::memcpy(&y, &b[i].f[k], 8);
                if (x != x && y != y) continue;            // both not a number; which NaN depends on operand order
                char t[160]; std::snprintf(t, sizeof t, "call %zu to %s, float argument %d: %g in the game, %g in the rewrite", i + 1, name(a[i].function).c_str(), k + 1, x, y);
                return t;
            }
        }
        // what the called function reads although the rewrite did not pass it: comparing only what was passed would never show it
        const FunctionFacts* callee = b[i].integers < 0 ? nullptr : factsOf(b[i].function);
        if (!callee) {
            // nothing is known about the called function (a virtual one): a number the game's code computed just before was meant for it
            for (int k = std::max(b[i].floats, 0); b[i].integers >= 0 && k < COMPUTED_NUMBERS; k++) {
                double number; std::memcpy(&number, &b[i].f[k], 8);
                if (a[i].computed[k] && a[i].f[k] != b[i].f[k] && number == NUMBER_NOT_PASSED && passes(a[i].from, k))
                    return "call " + std::to_string(i + 1) + " to " + name(b[i].function) + ": the game computes number " + std::to_string(k + 1) + " for it, the rewrite does not pass it (before " + name(a[i].from) + ")";
            }
            continue;
        }
        for (int k = 0; k < 8; k++)
            if (callee->reads >> k & 1 && !(b[i].integers >> k & 1) && a[i].r[k] != b[i].r[k] && b[i].r[k] == NOT_PASSED)
                return "call " + std::to_string(i + 1) + " to " + name(b[i].function) + ": the rewrite does not pass argument " + std::to_string(k + 1);
        for (int k = std::max(b[i].floats, 0); k < callee->numbers; k++) {
            double number; std::memcpy(&number, &b[i].f[k], 8);
            if (a[i].f[k] != b[i].f[k] && number == NUMBER_NOT_PASSED)
                return "call " + std::to_string(i + 1) + " to " + name(b[i].function) + ": the rewrite does not pass number " + std::to_string(k + 1);
        }
    }
    if (parted) *parted = n;
    if (a.size() != b.size())
        return "the game's code made " + std::to_string(a.size()) + " calls, the rewrite " + std::to_string(b.size()) + (a.size() > b.size() ? "; first missing: " + name(a[n].function) : "; first extra: " + name(b[n].function));
    if (atMost != SIZE_MAX) return "";
    // functions that ran: compared where both sides called the same one equally often (the rewrite may call its own version directly, which nothing sees)
    using Passed = MockRun::Impl::Passed;
    std::map<uint32_t, std::array<std::vector<const Passed*>, 3>> ran;
    for (const Passed& p : game.passed) ran[p.function][0].push_back(&p);
    for (const Passed& p : rewrite.passed) ran[p.function][1].push_back(&p);
    if (gameBefore) for (const Passed& p : gameBefore->passed) ran[p.function][2].push_back(&p);
    for (const auto& [function, lists] : ran) {
        const auto& [inGame, inRewrite, inGameBefore] = lists;
        if (inGame.size() != inRewrite.size()) continue;
        const FunctionFacts* facts = factsOf(function);
        for (size_t i = 0; i < inGame.size(); i++) {
            const Passed &g = *inGame[i], &w = *inRewrite[i];
            if (w.integers < 0) continue;          // not a call of the rewrite itself
            const Passed* before = inGameBefore.size() == inGame.size() ? inGameBefore[i] : nullptr;
            for (int k = 0; k < 8; k++) {
                if (!(w.integers >> k & 1) || uint32_t(g.r[k]) == NOT_PASSED || before && variesValue(before->r[k], g.r[k], w.width[k])) continue;
                if (!g.virtually && facts && !(facts->reads >> k & 1)) continue;
                const uint64_t keep = w.width[k] == 8 ? ~0ull : (1ull << 8 * w.width[k]) - 1;
                if (same(g.r[k] & keep, w.r[k] & keep, w.width[k])) continue;
                char t[200]; std::snprintf(t, sizeof t, "call %zu of %s, which runs, argument %d: 0x%llX in the game, 0x%llX in the rewrite", i + 1, name(function).c_str(), k + 1, (unsigned long long)g.r[k], (unsigned long long)w.r[k]);
                return t;
            }
            for (int k = 0; k < std::min(w.floats, FLOAT_ARGUMENTS); k++) {
                if (g.f[k] == w.f[k] || before && before->f[k] != g.f[k] || !g.virtually && facts && k >= facts->numbers) continue;
                double x, y; std::memcpy(&x, &g.f[k], 8); std::memcpy(&y, &w.f[k], 8);
                if (x == NUMBER_NOT_PASSED || x != x && y != y) continue;
                char t[200]; std::snprintf(t, sizeof t, "call %zu of %s, which runs, float argument %d: %g in the game, %g in the rewrite", i + 1, name(function).c_str(), k + 1, x, y);
                return t;
            }
        }
    }
    return "";
}
std::string compareCalls(const MockRun& game, const MockRun& rewrite, const MockRun* gameBefore) {
    return compareRuns(*game.impl, *rewrite.impl, gameBefore ? gameBefore->impl : nullptr);
}

// ---- does the game's own code do the same with other leftovers? ----
// A called function that is only answered fills nothing in, so the code may read what an earlier call left on the stack or in the upper
// half of a register, and take it for an object. What it does from then on says nothing about the rewrite. Such a run is found by running the
// game's code from the same start with its stack elsewhere and other upper halves.
// Only what differs between those two runs is left out.
namespace leftovers {
bool ofTheStack(uint32_t page) { return page >= currentStackLow && page < currentStackHigh || reachedThroughLeftovers(page); }

// The first word that the rewrite left different although both runs of the game's code agree on it; `varies` when the two do not agree somewhere.
std::string difference(const Left& game, const Left& rewrite, const Left& elsewhere, bool& varies) {
    std::string found;
    auto look = [&](const char* where, uint32_t at, const uint8_t* g, const uint8_t* w, const uint8_t* e, size_t size) {
        for (size_t o = 0; o < size; o += 4) {
            const uint32_t a = word(g + o), b = word(w + o);
            const uint32_t again = word(e + o);
            const bool moved = a >= game.at && a < game.at + BLOCK && again - elsewhere.at == a - game.at;          // a pointer into the object, which is elsewhere the second time
            if (!moved && !alike(a, again)) { varies = true; continue; }
            if (alike(a, b) || !found.empty()) continue;
            char text[160];
            std::snprintf(text, sizeof text, "%s 0x%zX differs: 0x%08X in the game, 0x%08X in the rewrite", where, at + o, a, b);
            found = text;
        }
    };
    look("the sandbox at", 0, game.block.data(), rewrite.block.data(), elsewhere.block.data(), std::min({game.block.size(), rewrite.block.size(), elsewhere.block.size()}));
    look("an object it made, at", 0, game.made.data(), rewrite.made.data(), elsewhere.made.data(), std::min({game.made.size(), rewrite.made.size(), elsewhere.made.size()}));
    std::set<uint32_t> pages;
    for (const Left* left : {&game, &rewrite, &elsewhere}) for (const auto& [page, content] : left->outside) if (!ofTheStack(page)) pages.insert(page);
    // The same words written to one page by the game's code, to another by its second run, and to a third by the rewrite: the page comes from
    // a stack address, as in a text that the test did not fill.
    auto written = [](const Left& left, uint32_t page) {
        std::vector<std::pair<uint32_t, uint32_t>> words;
        if (auto p = left.outside.find(page); p != left.outside.end())
            for (uint32_t o = 0; o < PAGE; o += 4) if (word(p->second.before.data() + o) != word(p->second.after.data() + o)) words.push_back({o, word(p->second.after.data() + o)});
        return words;
    };
    auto onlyIn = [&](const Left& left, const Left& other, const std::vector<std::pair<uint32_t, uint32_t>>& words) {          // a page with just these changes that the other did not touch
        for (const auto& [page, content] : left.outside) if (pages.count(page) && written(left, page) == words && written(other, page).empty()) return true;
        return false;
    };
    auto moved = [&](uint32_t page) {
        const auto inGame = written(game, page), inRewrite = written(rewrite, page);
        if (inGame.empty() == inRewrite.empty()) return false;
        const auto& words = inGame.empty() ? inRewrite : inGame;
        // the second run's place can be one that is left out, such as the stack itself: that the game does not write to its first place again is enough
        return onlyIn(game, elsewhere, words) && onlyIn(rewrite, elsewhere, words) && onlyIn(rewrite, game, words) && onlyIn(game, rewrite, words);
    };
    if (getenv("MCX_HARNESS_TRACE")) {          // what each run wrote outside the sandbox
        constexpr size_t MOST_SHOWN = 6;
        const std::pair<const char*, const Left*> runs[] = {{"the game", &game}, {"the rewrite", &rewrite}, {"the game on another stack", &elsewhere}};
        for (const auto& [who, left] : runs) for (uint32_t page : pages) {
            const auto words = written(*left, page);
            for (size_t i = 0; i < words.size() && i < MOST_SHOWN; i++) log("harness: %s wrote %08X at %08X (%zu of %zu words in this page)", who, words[i].second, page + words[i].first, i + 1, words.size());
        }
    }
    for (uint32_t page : pages) {
        if (moved(page)) { varies = true; continue; }
        const Page* start = nullptr;
        for (const Left* left : {&game, &rewrite, &elsewhere}) if (auto p = left->outside.find(page); p != left->outside.end()) start = &p->second;
        auto after = [&](const Left& left) { auto p = left.outside.find(page); return p == left.outside.end() ? start->before.data() : p->second.after.data(); };
        // where the game's two runs write to different places of a page, the place comes from an address on the stack
        // and what the rewrite writes elsewhere in that page is no mistake; what the game writes to the same place both times still counts
        const bool moves = std::memcmp(after(game), after(elsewhere), PAGE) != 0;
        for (size_t o = 0; o < PAGE; o += 4)
            if (!moves || word(after(game) + o) != word(start->before.data() + o)) look("memory at", page + uint32_t(o), after(game) + o, after(rewrite) + o, after(elsewhere) + o, 4);
    }
    pages.clear();
    for (const Left* left : {&game, &rewrite, &elsewhere}) for (const auto& [page, content] : left->globals) pages.insert(page);
    for (uint32_t page : pages) {
        auto after = [&](const Left& left) { auto p = left.globals.find(page); return p == left.globals.end() ? globalsAtStart.data() + (page - GLOBALS) : p->second.data(); };
        look("the game's global", page, after(game), after(rewrite), after(elsewhere), PAGE);
    }
    return found;
}

// How many calls the two runs of the game's code make to the same functions; SIZE_MAX if all.
// The first call that the game's code made on another object the second time: it took that object from what was left on the stack, as from a list
// with made-up ends that goes over the stack. How many calls follow, and of what, then depends on those leftovers too.
size_t firstOtherObject(const MockRun::Impl& a, const MockRun::Impl& b) {
    auto relevant = [](const MockRun::Impl& run) {
        std::vector<const Call*> all;
        for (const Call& c : run.calls) if (c.function != STRING_TIDY && c.function != OPERATOR_DELETE) all.push_back(&c);
        return all;
    };
    const std::vector<const Call*> x = relevant(a), y = relevant(b);
    for (size_t i = 0; i < std::min(x.size(), y.size()); i++) {
        const uint32_t p = uint32_t(x[i]->r[0]), q = uint32_t(y[i]->r[0]);
        const bool inBlock = p >= a.block && p < a.block + BLOCK && q >= b.block && q < b.block + BLOCK;
        if (x[i]->function == y[i]->function && !known(x[i]->function, Fact::ignoresFirst) && !inBlock && !alike(p, q)) return i;
    }
    return SIZE_MAX;
}

// What the rewrite wrote into its caller's frame, the game's code wrote too, as much further up as its frame lies: behind the end of the stack,
// which is not a frame of anybody. That happens to a made-up object on the stack whose method writes to a field far behind it.
bool wrotePastTheStackToo(const MockRun::Impl& game, const MockRun::Impl& rewrite, const Left& left, const std::vector<std::pair<uint32_t, uint8_t>>& writes) {
    auto onStack = [&](uint32_t v) { return v >= game.stackLow && v < game.stackHigh; };
    std::set<uint32_t> distances;
    for (size_t i = 0; i < std::min(game.calls.size(), rewrite.calls.size()); i++) {
        const uint32_t a = uint32_t(game.calls[i].r[0]), b = uint32_t(rewrite.calls[i].r[0]);
        if (game.calls[i].function == rewrite.calls[i].function && onStack(a) && onStack(b) && a > b) distances.insert(a - b);
    }
    return !writes.empty() && std::any_of(distances.begin(), distances.end(), [&](uint32_t distance) {
        return std::all_of(writes.begin(), writes.end(), [&](const auto& write) {
            const uint32_t at = write.first + distance;
            const auto page = left.outside.find(at & ~(PAGE - 1));
            return at >= game.stackHigh && page != left.outside.end() && page->second.after[at % PAGE] == write.second && page->second.before[at % PAGE] != write.second;
        });
    });
}

// The calls of the two versions, without a difference in which calls follow after the game's code went by leftovers.
std::string callsThatCount(const MockRun::Impl& game, const MockRun::Impl& rewrite, const MockRun::Impl& elsewhere, size_t common) {
    size_t parted = 0;
    const std::string found = compareRuns(game, rewrite, &elsewhere, common, &parted);
    const bool whichCalls = found.find(" calls, the rewrite ") != std::string::npos || found.find(": the game's code called ") != std::string::npos;
    return whichCalls && parted > firstOtherObject(game, elsewhere) ? "" : found;
}

size_t callsInCommon(const MockRun::Impl& a, const MockRun::Impl& b) {
    auto functions = [&](const MockRun::Impl& run) {
        std::vector<uint32_t> all;
        for (const Call& c : run.calls) if (c.function != STRING_TIDY && c.function != OPERATOR_DELETE) all.push_back(c.function >= run.stackLow && c.function < run.stackHigh ? run.stackLow : c.function);
        return all;
    };
    const std::vector<uint32_t> x = functions(a), y = functions(b);
    const size_t n = std::min(x.size(), y.size());
    for (size_t i = 0; i < n; i++) if (x[i] != y[i]) return i;
    return x.size() == y.size() ? SIZE_MAX : n;
}
}

// A copy of the process shares the memory through which the driver talks to the graphics card. Drawing code run on made-up objects would
// write into it, which ends the game's own drawing (a lost device) and leaves errors in the kernel's log: in the copy that memory is
// closed, and so are the files that lead to the card.
void leaveTheGraphicsCard() {
    auto leadsToTheCard = [](const std::string& path) { return path.find("nvidia") != std::string::npos || path.find("/dev/dri/") != std::string::npos; };
    std::vector<std::pair<uintptr_t, uintptr_t>> shared;
    std::ifstream maps("/proc/self/maps");
    for (std::string line; std::getline(maps, line);) {
        uintptr_t from, to; char access[8], path[256] = "";
        if (std::sscanf(line.c_str(), "%lx-%lx %7s %*s %*s %*s %255[^\n]", &from, &to, access, path) >= 3 && access[3] == 's' && leadsToTheCard(path)) shared.push_back({from, to});
    }
    for (auto [from, to] : shared) mmap(reinterpret_cast<void*>(from), to - from, PROT_NONE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE | MAP_FIXED, -1, 0);
    std::vector<int> files;
    std::error_code failed;
    for (const auto& entry : std::filesystem::directory_iterator("/proc/self/fd", failed))
        if (leadsToTheCard(std::filesystem::read_symlink(entry.path(), failed).string())) files.push_back(std::stoi(entry.path().filename().string()));
    for (int file : files) close(file);
}

// What the game keeps for each of its threads: pools of vectors, boxes and block states, and more. Every thread of the game's makes them when
// it starts. Without them the code under test would go by a null pointer wherever it takes a vector from the pool.
void makeThreadStorage(PPCContext& ctx) {
    struct Maker { uint32_t address, argument; };
    constexpr Maker MAKERS[] = {          // in the order in which the main thread calls them
        {0x829A6320, 16}, {0x821E66C8, 0}, {0x825CF5E8, 0}, {0x825DA238, 0}, {0x823DE220, 0}, {0x829E73D0, 0}, {0x824AF860, 0}, {0x823FD710, 0}, {0x8223F8F0, 0},
        {0x82348988, 0}, {0x824028D8, 0}, {0x8230B1C8, 10}};
    for (const Maker& maker : MAKERS) {
        ctx.r3.u64 = maker.argument;
        call(ctx, maker.address);
    }
}

// Starts on its own thread, and waits until the game has created the globals the rewritten code uses.
void start() {
    // what starts it is one of the tested methods itself, the one that registers the blocks
    static std::atomic<bool> started = false;
    if (started.exchange(true)) return;
    startHostThread([] {
        static GuestThread thread;
        setupThread(thread, 0x100000);
        setCurrentThread(&thread);
        currentStackLow = thread.stack; currentStackHigh = thread.stack + thread.stackSize;
        abi::current() = &thread.ctx;      // the SDK calls the game through the running thread's context
        for (int waited = 0;; waited++) {
            bool ready = true;
            for (uint32_t a : needed()) ready = ready && load32(a) != 0;
            if (ready) break;
            if (waited > 600) fatal("harness: the game did not create its entity data in 10 minutes");
            std::this_thread::sleep_for(std::chrono::seconds(1));
        }
        makeThreadStorage(thread.ctx);
        int rc = runAll();
        std::fflush(stderr);
        std::_Exit(rc);
    }, false);
}

namespace {
int reportTo = -1;
// Both results are not a number: which sign and which bits such a result has depends on the order of the operands.
bool bothNotANumber(const std::string& detail) {
    return detail == "returned nan in the game, -nan in the rewrite" || detail == "returned -nan in the game, nan in the rewrite" || detail == "returned nan in the game, nan in the rewrite" || detail == "returned -nan in the game, -nan in the rewrite";
}

// Both results are objects just made in the game's heap, which can't have the same address: what they hold is compared.
bool bothNewObjects(const std::string& detail) {
    const size_t at = detail.find(": returned ");
    unsigned long long a, b;
    if (!detail.starts_with("for ") || at == std::string::npos || std::sscanf(detail.c_str() + at, ": returned %llu in the game, %llu in the rewrite", &a, &b) != 2) return false;
    constexpr uint32_t HEAP = 0x60000000, HEAP_END = 0x80000000, COMPARED = 28;          // after that a sound has its running number
    if (a < HEAP || a >= HEAP_END || b < HEAP || b >= HEAP_END) return false;
    for (uint32_t o = 0; o < COMPARED; o += 4) if (!alike(load32(uint32_t(a) + o), load32(uint32_t(b) + o))) return false;
    return true;
}

// where a run hangs, for addr2line (MCX_HARNESS_DEBUG=1)
void printHang(int) {
    void* frames[40];
    backtrace_symbols_fd(frames, backtrace(frames, 40), 2);
}
}
void gameFinished() {
    if (reportTo >= 0 && write(reportTo, "#\n", 2) < 0) _exit(1);
}
void gameRepeats() {
    if (reportTo >= 0 && write(reportTo, "%\n", 2) < 0) _exit(1);
}

// is one of the texts in the comma-separated list part of the name?
bool namesOne(const std::string& list, const std::string& name) {
    for (size_t at = 0; at <= list.size();) {
        size_t end = std::min(list.find(',', at), list.size());
        if (end > at + 1 && list[at] == '^') {
            if (!name.compare(0, end - at - 1, list, at + 1, end - at - 1)) return true;
        } else if (end > at && name.find(list.substr(at, end - at)) != std::string::npos) return true;
        at = end + 1;
    }
    return false;
}

int runAll() {
    int runs = std::max(1, atoi(getenv("MCX_HARNESS")));
    uint64_t seed = getenv("MCX_HARNESS_SEED") ? strtoull(getenv("MCX_HARNESS_SEED"), nullptr, 0) : 1;
    const char* only = getenv("MCX_HARNESS_ONLY");
    bool verbose = getenv("MCX_HARNESS_VERBOSE") && *getenv("MCX_HARNESS_VERBOSE") == '1';
    log("harness: %zu rewritten methods, %d runs each, seed %llu", cases().size(), runs, (unsigned long long)seed);
    const rlimit noImage{0, 0};
    setrlimit(RLIMIT_CORE, &noImage);          // writing out the memory of a run that died takes longer than the patience below
    separatePhysicalMemory();
    openBeyondEnd();
    protectFunctionTable();
    const char* patience = getenv("MCX_HARNESS_HANG");
    const int hangMilliseconds = patience && *patience ? std::atoi(patience) : 2000;     // a run that reports nothing for this long hangs
    int tested = 0, clean = 0, different = 0, untestable = 0, totalRuns = 0;
    struct Stats { int same = 0, diff = 0, fault = 0; std::string first, faulted; };
    // Whether the game's code, with real callees, gets through the same start a second time (in a copy of the process).
    // The runs before it are done again first, because what they leave in memory is part of the start.
    auto getsThroughTwice = [&](Case& c, auto& seedFor, int firstRun, int run) {
        std::fflush(stderr);
        pid_t child = fork();
        if (child == 0) {
            leaveTheGraphicsCard();
            signal(SIGALRM, SIG_DFL);
            std::string detail;
            for (int i = firstRun; i <= run; i++) {
                alarm(3);                        // a hang ends the process
                gameTwice = i == run;
                Rng rng = seedFor(i);
                Verdict v = c.run(rng, detail, false);
                if (gameTwice) _exit(v == Verdict::Same ? 0 : 1);
            }
            _exit(1);
        }
        int status;
        waitpid(child, &status, 0);
        return WIFEXITED(status) && WEXITSTATUS(status) == 0;
    };
    // A run in which only the rewrite seemed to hang, once more with a minute of patience: with made-up sizes both can take about as long
    // as is waited for, and then one of them is done just in time and the other is not.
    constexpr int PATIENT_SECONDS = 60, PATIENT_RUNS = 3;
    auto sameWithPatience = [&](Case& c, auto& seedFor, int firstRun, int run, bool mocked) {
        std::fflush(stderr);
        pid_t child = fork();
        if (child == 0) {
            leaveTheGraphicsCard();
            signal(SIGALRM, SIG_DFL);
            std::string detail;
            for (int i = firstRun; i <= run; i++) {
                alarm(PATIENT_SECONDS);
                Rng rng = seedFor(i);
                const Verdict v = c.run(rng, detail, mocked);
                if (i == run) _exit(v == Verdict::Same ? 0 : 1);
            }
            _exit(1);
        }
        int status;
        waitpid(child, &status, 0);
        return WIFEXITED(status) && WEXITSTATUS(status) == 0;
    };
    auto runPass = [&](Case& c, bool mocked) {
        int same = 0, diff = 0, fault = 0;
        std::string first, faulted;
        auto seedFor = [&](int run) { return Rng{seed * 1000003 + std::hash<std::string>{}(c.name) * 31 + (mocked ? 17 : 0) + uint64_t(run) * 7919 + 1}; };
        // The game's code is given artificial objects and may write through garbage pointers, so the
        // runs happen in a copy of the process (fork); a crash or hang there costs one run, not the game.
        int stopped = 0, patient = 0;
        for (int start = 0; start < runs;) {
            int fds[2];
            if (pipe(fds)) fatal("harness: pipe failed");
            std::fflush(stderr);
            pid_t child = fork();
            if (child == 0) {
                leaveTheGraphicsCard();
                close(fds[0]);
                signal(SIGUSR1, printHang);
                reportTo = fds[1];
                for (int i = start; i < runs; i++) {
                    // MCX_HARNESS_ATTEMPT=<n>: with MCX_HARNESS_TRACE, traces only this attempt; the others run too, as it may depend on them
                    static const char* const single = getenv("MCX_HARNESS_ATTEMPT");
                    static const bool traced = getenv("MCX_HARNESS_TRACE") != nullptr;
                    if (single && traced) { if (i == atoi(single)) setenv("MCX_HARNESS_TRACE", "1", 1); else unsetenv("MCX_HARNESS_TRACE"); }
                    if (getenv("MCX_HARNESS_DEBUG")) log("harness: attempt %d", i);
                    Rng rng = seedFor(i);
                    std::string detail;
                    static const bool exactly = getenv("MCX_HARNESS_EXACT") != nullptr;          // watch every run: finds what is written wrongly outside the sandbox
                    undo::wanted = exactly;
                    Verdict v = c.run(rng, detail, mocked);
                    undo::wanted = false;
                    if (v == Verdict::Different && mocked && !exactly) {          // once more, with everything undone in between that the game's code wrote
                        Rng sameStart = seedFor(i);
                        std::string stillDifferent;
                        undo::wanted = true;
                        const Verdict exact = c.run(sameStart, stillDifferent, mocked);
                        undo::wanted = false;
                        if (exact == Verdict::Same) v = exact;
                        else if (exact == Verdict::Different) detail = stillDifferent;
                    }
                    if (v == Verdict::Different && (bothNotANumber(detail) || bothNewObjects(detail))) v = Verdict::Same;
                    if (v == Verdict::Different && !mocked && !gameWipedTheStack && !whatWasLeft.empty()) {
                        std::vector<Left> left = std::move(whatWasLeft);
                        const Returned returned = gameReturned;
                        whatWasLeft.clear();
                        Rng sameStart = seedFor(i);
                        std::string unused;
                        otherLeftovers = true;
                        const Verdict elsewhere = c.run(sameStart, unused, false);
                        otherLeftovers = junkAtEntry = false;
                        (void)elsewhere;          // the runs after the first one say nothing here
                        if (!whatWasLeft.empty()) {
                            bool varies = false;
                            std::string real;
                            for (Left* l : {&left[0], &whatWasLeft[0]}) { l->outside.clear(); l->made.clear(); }
                            if (left.size() == 2) real = leftovers::difference(left[0], left[1], whatWasLeft[0], varies);
                            const bool decimal = detail.find('.') != std::string::npos;
                            const bool returnsOther = decimal ? returned.decimal != gameReturned.decimal : uint32_t(returned.whole) != uint32_t(gameReturned.whole);
                            const bool elseDifferent = detail.starts_with("only the rewrite") || detail.find("its caller's stack frame") != std::string::npos || detail.find("big argument") != std::string::npos || detail.starts_with("returned") && !returnsOther;
                            if (real.empty() && elseDifferent) real = detail;
                            if (!real.empty()) detail = real;
                            else { v = Verdict::Fault; detail = "the game's code goes by what earlier calls left on the stack"; }
                        }
                    }
                    if (v == Verdict::Different && mocked && !gameWipedTheStack && endedRuns.size() == 2) {
                        const std::vector<MockRun::Impl> runs = std::move(endedRuns);
                        const std::vector<Left> left = std::move(whatWasLeft);
                        const auto frameWrites = callersFrameWrites;
                        const std::string first = detail;
                        for (const uint32_t shift : OTHER_STACKS) {
                        if (v != Verdict::Different) break;
                        endedRuns.clear();
                        whatWasLeft.clear();
                        Rng sameStart = seedFor(i);
                        std::string unused;
                        undo::wanted = otherLeftovers = true;
                        otherStack = shift;
                        const Verdict elsewhere = c.run(sameStart, unused, mocked);
                        undo::wanted = otherLeftovers = false;
                        otherStack = OTHER_STACK;
                        if (getenv("MCX_HARNESS_DEBUG")) log("harness: with other leftovers: %s, %zu left, %zu ended; %s", elsewhere == Verdict::Fault ? "fault" : elsewhere == Verdict::Same ? "same" : "different", whatWasLeft.size(), endedRuns.size(), unused.c_str());
                        // from a start where all that a run changes is put back, the two do the same: the first time the rewrite saw what the game's run left
                        if (elsewhere == Verdict::Same) v = Verdict::Same;
                        else if (elsewhere != Verdict::Fault && endedRuns.size() == 2 && !whatWasLeft.empty()) {
                            const size_t common = leftovers::callsInCommon(runs[0], endedRuns[0]);
                            bool varies = false;
                            std::string real;
                            if (left.size() == 2) real = leftovers::difference(left[0], left[1], whatWasLeft[0], varies);
                            const std::string calls = leftovers::callsThatCount(runs[0], runs[1], endedRuns[0], common);
                            if (!calls.empty()) real += (real.empty() ? "" : "; ") + calls;
                            // what the method returns, a fault, and its caller's frame count as long as the game's code goes the same way both times
                            const bool elseDifferent = first.starts_with("returned") || first.starts_with("only the rewrite") || first.find("its caller's stack frame") != std::string::npos;
                            const bool decimal = first.find('.') != std::string::npos && first.starts_with("returned");
                            const bool returnsOther = first.starts_with("returned") && (decimal ? runs[0].decimal != endedRuns[0].decimal : uint32_t(runs[0].whole) != uint32_t(endedRuns[0].whole));
                            const bool pastTheStack = first.find("its caller's stack frame") != std::string::npos && left.size() == 2 && leftovers::wrotePastTheStackToo(runs[0], runs[1], left[0], frameWrites);
                            if (real.empty() && common == SIZE_MAX && elseDifferent && !returnsOther && !pastTheStack) real = first;
                            if (!real.empty()) detail = real;
                            else { v = Verdict::Fault; detail = "the game's code goes by what earlier calls left on the stack"; }
                        }
                        // with other leftovers the game's code does not get to its end: the calls it made until it went another way still count
                        else if (elsewhere == Verdict::Fault && whatWasLeft.empty() && !endedRuns.empty()) {
                            const size_t common = leftovers::callsInCommon(runs[0], endedRuns[0]);
                            if (common != SIZE_MAX) {
                                const std::string calls = leftovers::callsThatCount(runs[0], runs[1], endedRuns[0], common);
                                if (calls.empty()) { v = Verdict::Fault; detail = "the game's code goes by what earlier calls left on the stack"; }
                                else detail = calls;
                            }
                        }
                        }
                        gameWipedTheStack = false;
                    }
                    if (v == Verdict::Different && gameWipedTheStack) { v = Verdict::Fault; detail = "the game's code wrote over its own stack"; }
                    std::string line = std::to_string(i) + (v == Verdict::Same ? " S " : v == Verdict::Fault ? " F " : " D ") + detail + "\n";
                    if (write(fds[1], line.data(), line.size()) < 0) _exit(1);
                }
                _exit(0);
            }
            close(fds[1]);
            std::string pending;
            int last = start - 1;
            bool hung = false, gameRepeating = false, gameDone = false;      // the game's code got through the run after the last report
            for (;;) {
                struct pollfd p{fds[0], POLLIN, 0};
                if (poll(&p, 1, gameDone ? 5 * hangMilliseconds : hangMilliseconds) <= 0) {          // more for the rewrite: the game's code may have needed most of its time too
                    hung = true;
                    if (getenv("MCX_HARNESS_DEBUG")) { kill(child, SIGUSR1); usleep(300000); }
                    kill(child, SIGKILL);
                    break;
                }        // a hang
                char buf[4096];
                ssize_t n = read(fds[0], buf, sizeof buf);
                if (n <= 0) break;
                pending.append(buf, size_t(n));
                for (size_t nl; (nl = pending.find('\n')) != std::string::npos; pending.erase(0, nl + 1)) {
                    if (pending[0] == '#') { gameDone = true; continue; }
                    if (pending[0] == '%') { gameRepeating = true; continue; }
                    gameDone = gameRepeating = false;
                    int run = atoi(pending.c_str());
                    char kind = pending[pending.find(' ') + 1];
                    std::string detail = pending.substr(pending.find(' ') + 3, nl - pending.find(' ') - 3);
                    last = run;
                    if (kind == 'S') same++;
                    else if (kind == 'F') { if (!fault++) faulted = detail; }
                    else {
                        if (!diff++) first = detail;
                        if (verbose) log("harness: %s: %s", c.name.c_str(), detail.c_str());
                    }
                }
            }
            close(fds[0]);
            int status; waitpid(child, &status, 0);
            if (last < runs - 1) {   // the run after the last report ended the process: crashed, hung, or called the game's own exit
                if (gameDone && !mocked && (gameRepeating || !getsThroughTwice(c, seedFor, start, last + 1))) {
                    if (!fault++) faulted = "not comparable for real: the game's own code does not get through the same start twice";
                } else if (gameDone && hung && patient++ < PATIENT_RUNS && sameWithPatience(c, seedFor, start, last + 1, mocked)) {
                    same++;
                } else if (gameDone) {
                    if (!diff++) first = hung ? "only the rewrite hung" : "only the rewrite stopped the process (signal " + std::to_string(WIFSIGNALED(status) ? WTERMSIG(status) : 0) + ")";
                } else if (!fault++) faulted = "the game's code hung or stopped the process";
                last++;
                if (same + diff == 0 && ++stopped >= 3) break;      // it never gets anywhere: give up on this pass
            }
            start = last + 1;
        }
        return Stats{same, diff, fault, first, faulted};
    };
    // Methods that can only be compared with their callees mocked, and why. For real, a callee needs more of an
    // object than the fixtures build, and reads whatever happens to be at a garbage address.
    static const struct { const char* name; const char* why; } mockedOnly[] = {
        {"Level::init2", "starts its random numbers from the time"},
        {"SoundEngine::construct", "starts its random numbers from the time, and picks the first song with them"},
        {"Renderer::generateTextureCoordinate", "the test has no drawing state of its own, and the two versions write to none in different ways"},
        {"LevelRenderer::createStars", "each run fills the game's own drawing buffer further"},
        {"Painting::moveTo", "setPos reads the picture's size through the painting's picture pointer"},
        {"ItemEntity::_init", "draws from a random generator shared by all items, which the game's run advances"},
        {"Villager::finalizeSpawn", "picks the profession from a random generator shared by all villagers, which the game's run advances"},
        {"FireworksRocketEntity::addAdditionalSaveData", "saving a garbage item stack for real can loop without end"},
        {"ThrowableProjectile::addAdditionalSaveData", "naming a garbage block for real can loop without end"},
    };
    bool mocking = mockingAvailable() && (!getenv("MCX_HARNESS_MOCKS") || *getenv("MCX_HARNESS_MOCKS") != '0');
    log("harness: callees %s", mocking ? "are also mocked in a second pass" : "run for real only (use the harness build, MCX_HARNESS_BUILD=1, to mock them)");
    int mockedClean = 0, partly = 0;
    for (Case& c : cases()) {
        if (only && !namesOne(only, c.name)) continue;
        bool skipReal = false;
        for (const auto& m : mockedOnly) skipReal |= c.name == m.name;
        Stats real = skipReal ? Stats{} : runPass(c, false);
        Stats fake = mocking ? runPass(c, true) : Stats{};
        bool onlyPart = false;
        if (!(real.same + real.diff + fake.same + fake.diff)) {
            almostEmpty = true;
            const Stats realAgain = skipReal ? Stats{} : runPass(c, false), fakeAgain = mocking ? runPass(c, true) : Stats{};
            if (realAgain.same + realAgain.diff + fakeAgain.same + fakeAgain.diff) { real = realAgain; fake = fakeAgain; }
            shortLists = !(real.same + real.diff + fake.same + fake.diff);
            if (shortLists) {
                const Stats realLast = skipReal ? Stats{} : runPass(c, false), fakeLast = mocking ? runPass(c, true) : Stats{};
                if (realLast.same + realLast.diff + fakeLast.same + fakeLast.diff) { real = realLast; fake = fakeLast; }
            }
            almostEmpty = shortLists = false;
            untilStopped = mocking && !(real.same + real.diff + fake.same + fake.diff);
            if (untilStopped) {
                Stats part = runPass(c, true);
                if (!(part.same + part.diff)) {
                    almostEmpty = shortLists = true;
                    part = runPass(c, true);
                    almostEmpty = shortLists = false;
                }
                if (part.same + part.diff) { fake = part; onlyPart = true; partly++; }
            }
            untilStopped = false;
        }
        // a function that makes objects may be filed under the class it makes, while what it is given is something else
        const bool makes = c.name.find("::construct") != std::string::npos || c.name.find("::create") != std::string::npos;
        if ((real.diff || fake.diff) && makes) {
            NeutralObject neutral;
            const Stats realAgain = skipReal ? Stats{} : runPass(c, false), fakeAgain = mocking ? runPass(c, true) : Stats{};
            if (!realAgain.diff && !fakeAgain.diff && realAgain.same + fakeAgain.same) { real = realAgain; fake = fakeAgain; }
        }
        totalRuns += real.same + real.diff + fake.same + fake.diff;
        std::string note = std::to_string(real.same + real.diff) + " runs";
        if (mocking) note += ", " + std::to_string(fake.same + fake.diff) + " with mocked calls";
        if (onlyPart) note += ", up to where the test stops it";
        if (real.diff || fake.diff) {
            different++;
            log("harness: DIFFERENT %-44s %s; %s: %s", c.name.c_str(), note.c_str(), real.diff ? "real callees" : "mocked callees", (real.diff ? real.first : fake.first).c_str());
        } else if (real.same + fake.same) {
            clean++;
            if (fake.same) mockedClean++;
            log("harness: same      %-44s %s", c.name.c_str(), note.c_str());
        } else {
            untestable++;
            log("harness: needs a world %-39s (%s)", c.name.c_str(), (mocking ? fake.faulted : real.faulted).c_str());
        }
        tested++;
    }
    log("harness: %d methods: %d identical (%d of them also with mocked calls), %d different, %d could not run; %d runs compared; %d only up to where the test stops them", tested, clean, mockedClean, different, untestable, totalRuns, partly);
    return different ? 1 : 0;
}

} // namespace mcx::harness

namespace mcx::harness {
bool gameTwice = false;
bool faultedAtNull() { return faultWasNull; }
bool dividedByZero() { return !fatalText[0] && faultWasDivision; }
NeutralObject::NeutralObject() { neutralObject = true; }
NeutralObject::~NeutralObject() { neutralObject = false; }
NullPageClosed::NullPageClosed() { nullPageClosed = true; mprotect(g_base, 0x1000, PROT_NONE); }
NullPageClosed::~NullPageClosed() { mprotect(g_base, 0x1000, PROT_READ | PROT_WRITE); nullPageClosed = false; }
std::string where() { if (fatalText[0]) return fatalText; char t[32]; std::snprintf(t, sizeof t, "guest address 0x%08X", faultAddress); return t; }
}

namespace mcx::harness {
// A call to something that is not a function (a garbage vtable entry in an artificial object): recorded and answered
// like a mocked call, the same way for the game's code and the rewrite.
void unknownCall(PPCContext& ctx, uint32_t target) {
    if (!mock) fatal("call to 0x%08X, which is not a function", target);
    answer(ctx, target);
}
void callIndirect(PPCContext& ctx, uint8_t* base, uint32_t target) {
    PPCFunc* f = nullptr;
    if (target >= PPC_CODE_BASE && target < PPC_IMAGE_BASE + PPC_IMAGE_SIZE) f = PPC_LOOKUP_FUNC(base, target);
    calledVirtually = mock && f;
    if (f) f(ctx, base); else unknownCall(ctx, target);
}
}

namespace mcx::harness {
// An artificial object's garbage pointers lead to memory nobody mapped: give each page touched zeros (this only ever
// runs in the forked copy), up to a limit, and let the faulting instruction run again.
bool demandPage(uint32_t guestAddress) {
    if (inFunctionTable(guestAddress)) return false;
    if (++demandPages > 4000) return false;
    void* page = mmap(g_base + (guestAddress & ~0xFFFu), 0x1000, PROT_READ | PROT_WRITE, MAP_FIXED | MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (page != MAP_FAILED) { mappedOnDemand.push_back(guestAddress & ~0xFFFu); undo::opened(guestAddress & ~0xFFFu); }
    return page != MAP_FAILED;
}
}

namespace mcx::harness::undo {
namespace {
constexpr uint64_t END_OF_MEMORY = 0x100000000ull;
constexpr uint32_t FIRST = 0x2000;                          // the pages before are cleared for every run
uint32_t pageOf(uint32_t address) { return address & ~(PAGE_BYTES - 1); }
uint32_t blockEnd() { return pageOf(blockAt + blockBytes + PAGE_BYTES - 1); }
bool leftOut(uint32_t address) {
    return address < FIRST || address >= GLOBALS && address < GLOBALS_END || address >= blockAt && address < blockEnd() || inFunctionTable(address)
        || address >= currentStackLow - PAGE_BYTES && address < currentStackLow;          // the closed page below the stack
}
// every stretch of memory that is watched
template <class F> void stretches(F each) {
    static const uint32_t table = [] { uint32_t at = GLOBALS_END; while (!inFunctionTable(at)) at += PAGE_BYTES; return at; }();
    static const uint32_t tableEnd = [] { uint32_t at = table; while (inFunctionTable(at)) at += PAGE_BYTES; return at; }();
    std::pair<uint64_t, uint64_t> gaps[] = {{GLOBALS, GLOBALS_END}, {blockAt, blockEnd()}, {table, tableEnd}, {currentStackLow - PAGE_BYTES, currentStackLow}};
    std::sort(std::begin(gaps), std::end(gaps));
    uint64_t from = FIRST;
    for (auto [gap, end] : gaps) { if (gap > from) each(from, gap); from = std::max(from, end); }
    if (from < END_OF_MEMORY) each(from, END_OF_MEMORY);
}
void allow(int access) { stretches([&](uint64_t from, uint64_t to) { if (mprotect(g_base + from, to - from, access)) fatal("harness: cannot change the access to memory"); }); }
}
// Closing all memory for writing takes the kernel tens of milliseconds, as does opening it. So it stays closed from the first watched run
// of a process on: a write opens its page (for the harness's own writes between the runs that is all that happens), and before the next
// run only the pages that were opened are closed again.
bool closed = false;
uint32_t closedFor[3];                                      // the places that are left open: sandbox, its size, stack
std::vector<uint32_t> openPages;
void openEverything() {
    if (!closed) return;
    const uint32_t nextAt = blockAt, nextBytes = blockBytes;
    blockAt = closedFor[0]; blockBytes = closedFor[1];          // what was closed, that is everything but the sandbox of then
    allow(PROT_READ | PROT_WRITE);
    blockAt = nextAt; blockBytes = nextBytes;
    closed = false;
    openPages.clear();
}
void closeEverything() {
    const uint32_t places[] = {blockAt, blockBytes, currentStackLow};
    if (closed && !std::equal(places, places + 3, closedFor)) openEverything();
    if (!closed) { allow(PROT_READ); std::copy(places, places + 3, closedFor); }
    std::sort(openPages.begin(), openPages.end());
    for (size_t i = 0, end; i < openPages.size(); i = end) {
        for (end = i + 1; end < openPages.size() && openPages[end] - openPages[i] == (end - i) * PAGE_BYTES;) end++;
        if (mprotect(g_base + openPages[i], (end - i) * PAGE_BYTES, PROT_READ)) fatal("harness: cannot change the access to memory");
    }
    openPages.clear();
    closed = true;
}
void opened(uint32_t page) { if (closed) openPages.push_back(page); }
void watch(uint32_t block, uint32_t bytes) {
    if (watching) return;
    if (!copies) {
        void* room = mmap(nullptr, size_t(MOST_PAGES) * PAGE_BYTES, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE, -1, 0);
        if (room == MAP_FAILED) fatal("harness: no memory for the copies of pages");
        copies = static_cast<uint8_t*>(room);
    }
    blockAt = block; blockBytes = bytes; kept = 0;
    behindTheBlock.assign(ptr(block + bytes), ptr(blockEnd()));
    keepHeaps();
    closeEverything();
    watching = true;
}
void watchRealRun() { watch(realRunsFor, BLOCK); }
void letGo() { watching = false; }
void putBack() {
    letGo();
    if (!wanted) return;
    for (uint32_t i = 0; i < kept; i++) std::memcpy(g_base + keptAt[i], copies + size_t(i) * PAGE_BYTES, PAGE_BYTES);
    std::memcpy(ptr(blockAt + blockBytes), behindTheBlock.data(), behindTheBlock.size());
    putHeapsBack();
    kept = 0;
}
std::map<uint32_t, Page> changedPages() {
    std::map<uint32_t, Page> all;
    if (!wanted) return all;
    for (uint32_t i = 0; i < kept; i++) {
        const uint8_t *before = copies + size_t(i) * PAGE_BYTES, *after = g_base + keptAt[i];
        if (std::memcmp(before, after, PAGE_BYTES)) all[keptAt[i]] = {{before, before + PAGE_BYTES}, {after, after + PAGE_BYTES}};
    }
    return all;
}
bool keepPage(uint32_t address) {
    if (!closed || leftOut(address)) return false;
    const uint32_t page = pageOf(address);
    if (std::find(openPages.begin(), openPages.end(), page) != openPages.end()) return false;          // open already: something else is wrong
    if (!watching) {
        if (openPages.size() >= MOST_PAGES) { openEverything(); return true; }
        openPages.push_back(page);
        return !mprotect(g_base + page, PAGE_BYTES, PROT_READ | PROT_WRITE);
    }
    if (kept == MOST_PAGES) {
        static const bool wantsToKnow = getenv("MCX_HARNESS_DEBUG");
        if (wantsToKnow) log("harness: the run has changed the %u pages that can be kept; the next would be %08X", MOST_PAGES, page);
        return false;
    }
    openPages.push_back(page);
    std::memcpy(copies + size_t(kept) * PAGE_BYTES, g_base + page, PAGE_BYTES);
    keptAt[kept++] = page;
    return !mprotect(g_base + page, PAGE_BYTES, PROT_READ | PROT_WRITE);
}
}
