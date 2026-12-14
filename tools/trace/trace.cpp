// The recorder of the tracing build (see prologue.h). Reads the game's vtable addresses from
// MCX_TRACE_VTABLES (one hexadecimal address per line) and rewrites MCX_TRACE_OUT every few
// seconds: function, calls, then "argument:vtable:count" for what was seen.
#include "prologue.h"
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <thread>
#include <unordered_set>

namespace {
std::atomic<McxTraceSlot*> slots{nullptr};

const std::unordered_set<uint32_t>& vtables() {
    static const std::unordered_set<uint32_t> set = [] {
        std::unordered_set<uint32_t> out;
        const char* path = getenv("MCX_TRACE_VTABLES");
        if (FILE* f = path ? std::fopen(path, "r") : nullptr) {
            unsigned a;
            while (std::fscanf(f, "%x", &a) == 1) out.insert(a);
            std::fclose(f);
        }
        std::fprintf(stderr, "[trace] %zu vtables\n", out.size());
        return out;
    }();
    return set;
}

void write() {
    const char* path = getenv("MCX_TRACE_OUT");
    if (!path) return;
    std::string partial = std::string(path) + ".partial";
    FILE* f = std::fopen(partial.c_str(), "w");
    if (!f) return;
    for (McxTraceSlot* s = slots.load(); s; s = s->next) {
        std::fprintf(f, "%s\t%u", s->name, s->calls.load());
        for (int a = 0; a < 4; a++)
            for (int i = 0; i < 6; i++)
                if (uint32_t v = s->vtable[a][i]) std::fprintf(f, "\t%d:%08X:%u", a, v, s->seen[a][i].load());
        std::fputc('\n', f);
    }
    std::fclose(f);
    std::rename(partial.c_str(), path);
}

const bool writer = [] {
    std::thread([] { for (;;) { std::this_thread::sleep_for(std::chrono::seconds(5)); write(); } }).detach();
    return true;
}();
} // namespace

McxTraceSlot::McxTraceSlot(const char* name) : name(name) {
    next = slots.load();
    while (!slots.compare_exchange_weak(next, this)) {}
}

void mcxTraceRecord(McxTraceSlot& slot, const PPCContext& ctx, const uint8_t* base) {
    slot.calls.fetch_add(1, std::memory_order_relaxed);
    const uint32_t args[4] = {ctx.r3.u32, ctx.r4.u32, ctx.r5.u32, ctx.r6.u32};
    for (int a = 0; a < 4; a++) {
        // the whole 4 GB guest space is mapped, so any aligned value can be read through
        if (args[a] < 0x10000 || (args[a] & 3)) continue;
        uint32_t v = __builtin_bswap32(*reinterpret_cast<const uint32_t*>(base + args[a]));
        if (v < 0x82000000u || v >= 0x84800000u || !vtables().count(v)) continue;
        for (int i = 0; i < 6; i++) {
            uint32_t expected = 0;
            if (slot.vtable[a][i] == v || slot.vtable[a][i].compare_exchange_strong(expected, v) || expected == v) {
                slot.seen[a][i].fetch_add(1, std::memory_order_relaxed);
                break;
            }
        }
    }
}
