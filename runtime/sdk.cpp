// PC support for the modding SDK (sdk/include/mcx/sdk.h): the calling thread's context, mod
// switches and settings, and the events several mods can listen to.
#include <mcx/sdk.h>
#include <mcx/game/Block.h>
#include "guest.h"
#include <cstdarg>
#include <cstdlib>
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

PPCFunc* gameFunction(uint32_t address) {
    PPCFunc* function = PPC_LOOKUP_FUNC(g_base, address);
    if (!function) fatal("SDK: no game function at 0x%08X", address);
    return function;
}

Mod::Mod(const char* name, const char* description) : name(name), description(description) { mods().push_back(this); }
bool Mod::enabled() const {
    return std::strcmp(name, "core") == 0 || requested().count("all") || requested().count(name);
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

MCX_OVERRIDE(core, 822562B0, blocksInit, ()) {
    blocksInit.original();
    static bool listed;
    if (!listed) {
        listed = true;
        for (const Mod* m : mods())
            if (m != &core && m->enabled()) log("mod %s enabled: %s", m->name, m->description);
    }
    for (auto& [mod, listener] : blockListeners())
        if (mod->enabled()) listener();
}
