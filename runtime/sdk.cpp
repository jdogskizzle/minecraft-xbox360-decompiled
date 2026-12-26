// PC support for the modding SDK (sdk/include/mcx/sdk.h): the calling thread's context, mod
// switches and settings, and the events several mods can listen to.
#include "heap_check.h"
#include <mcx/sdk.h>
#include <mcx/game/Block.h>
#include "guest.h"
#include <cstdarg>
#include <cstdlib>
#include <map>
#include <mutex>
#include <set>
#include <vector>

using namespace mcx;

namespace {

std::vector<const Mod*>& mods() { static std::vector<const Mod*> v; return v; }
std::vector<std::pair<const Mod*, void (*)()>>& blockListeners() { static std::vector<std::pair<const Mod*, void (*)()>> v; return v; }

// MCX_MODS: comma-separated mod names, or "all"
const std::set<std::string>& requested() {
    static const std::set<std::string> names = [] {
        std::set<std::string> out;
        std::string list = getenv("MCX_MODS") ? getenv("MCX_MODS") : "", name;
        for (char c : list + ",") {
            if (c != ',') { if (c != ' ') name += c; continue; }
            if (!name.empty()) out.insert(name);
            name.clear();
        }
        return out;
    }();
    return names;
}

// the SDK's own override, shared by every listener
const Mod core("core", "events for mods");

} // namespace

namespace mcx {

PPCContext*& abi::current() { static thread_local PPCContext* context; return context; }
PPCContext& abi::require() {
    if (!current()) fatal("SDK: game functions can only be used inside an override or an event");
    return *current();
}

namespace {
thread_local uint32_t pendingTarget;
void unknownFunction(PPCContext& ctx, uint8_t*) { harness::unknownCall(ctx, pendingTarget); }
}

// MCX_FATAL_MEMORY=868,0: before giving up on a call, print the memory of the object the running rewrite was called on, then what
// its word at 0x868 leads to, then what that one's word at 0 leads to.
static void describeObject() {
    const char* path = getenv("MCX_FATAL_MEMORY");
    if (!path || !abi::current()) return;
    for (uint32_t given : {abi::current()->r4.u32, abi::current()->r5.u32, abi::current()->r6.u32}) {
        fprintf(stderr, "[mcx] memory at 0x%08X (given):", given);
        for (int i = 0; given >= 0x10000 && i < 8; i++) fprintf(stderr, " %08X", uint32_t(*reinterpret_cast<be<uint32_t>*>(g_base + given + 4 * i)));
        fprintf(stderr, "\n");
    }
    uint32_t at = abi::current()->r3.u32;
    for (;;) {
        fprintf(stderr, "[mcx] memory at 0x%08X:", at);
        for (int i = 0; at >= 0x10000 && i < 32; i++) fprintf(stderr, " %08X", uint32_t(*reinterpret_cast<be<uint32_t>*>(g_base + at + 4 * i)));
        fprintf(stderr, "\n");
        if (heapcheck::wanted()) heapcheck::describe(at);
        if (!*path || at < 0x10000) return;
        char* end;
        at = *reinterpret_cast<be<uint32_t>*>(g_base + at + strtoul(path, &end, 16));
        path = *end == ',' ? end + 1 : end;
    }
}

PPCFunc* gameFunction(uint32_t address) {
    PPCFunc* function = nullptr;
    if (address >= PPC_CODE_BASE && address < PPC_IMAGE_BASE + PPC_IMAGE_SIZE) function = PPC_LOOKUP_FUNC(g_base, address);
#ifdef MCX_HARNESS_BUILD
    if (!function) { pendingTarget = address; return unknownFunction; }     // an artificial object's garbage vtable: the test harness mocks it
#endif
    if (!function) { describeObject(); fatal("SDK: no game function at 0x%08X", address); }
    return function;
}

bool Mod::findLive() const { return option("live", 0) != 0; }
bool Mod::alone() const {
    static const bool wanted = getenv("MCX_MOD_ALONE") && atoi(getenv("MCX_MOD_ALONE"));
    return wanted && live();
}
void reportCheck(const Mod& mod, const char* what, bool same, const std::string& detail) {
    static std::map<std::string, std::pair<uint64_t, uint64_t>> counts;     // calls, mismatches
    static std::mutex lock;
    std::lock_guard g(lock);
    auto& [calls, bad] = counts[std::string(mod.name) + ":" + what];
    calls++;
    if (!same) bad++;
    if (calls == 1) mod.log("%s: first call%s", what, same ? " (matches the game)" : "");
    if (!same && bad <= 3) mod.log("MISMATCH in %s: %s", what, detail.c_str());
    if (same && calls == 1000) mod.log("%s: 1000 calls, %llu mismatches", what, (unsigned long long)bad);
}

namespace {
thread_local std::vector<std::pair<const void*, int>> running;
}
thread_local int abi::lastCallIntegers = -1, abi::lastCallFloats = -1;
thread_local uint32_t abi::upperHalves = 0;
thread_local uint8_t abi::lastCallWidth[8] = {4, 4, 4, 4, 4, 4, 4, 4};
abi::OverrideScope::OverrideScope(const void* object, int slot) { running.push_back({object, slot}); }
abi::OverrideScope::~OverrideScope() { running.pop_back(); }
bool abi::inOverride(const void* object, int slot) {
    for (auto& r : running) if (r.first == object && r.second == slot) return true;
    return false;
}

Mod::Mod(const char* name, const char* description) : name(name), description(description) { mods().push_back(this); }
bool Mod::findEnabled() const {
    return std::strcmp(name, "core") == 0 || requested().count("all") || requested().count(name) ||
           (requested().count("rewrites") && std::strncmp(name, "rewrite_", 8) == 0);   // every rewritten class
}
double Mod::option(const char* key, double fallback) const {
    std::string variable = std::string("MCX_MOD_") + name + "_" + key;
    for (char& c : variable) c = char(std::toupper(uint8_t(c)));
    const char* value = getenv(variable.c_str());
    return value ? std::atof(value) : fallback;
}
void Mod::log(const char* format, ...) const {
    char text[512];
    va_list args; va_start(args, format); std::vsnprintf(text, sizeof text, format, args); va_end(args);
    mcx::log("mod %s: %s", name, text);
}

OnBlocksReady::OnBlocksReady(const Mod& mod, void (*listener)()) { blockListeners().push_back({&mod, listener}); }

} // namespace mcx

namespace {
inline constexpr Function<MCX_ADDRESS(MCX_ADDR_Blocks_init), void()> blocksInit{};
}

MCX_REWRITTEN(822562B0);
MCX_OVERRIDE(core, 822562B0, blocksInit, ()) {
    if (rewritten_822562B0) abi::invoke<void>(rewritten_822562B0);
    else blocksInit.original();
    static bool listed;
    if (!listed) {
        listed = true;
        for (const Mod* m : mods())
            if (m != &core && m->enabled()) log("mod %s enabled: %s", m->name, m->description);
    }
    for (auto& [mod, listener] : blockListeners())
        if (mod->enabled()) listener();
    if (getenv("MCX_HARNESS")) {      // the differential test harness (runtime/harness.cpp) instead of the title
        harness::start();
    }
}
