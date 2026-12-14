// Force-included when building the tracing variant of the recompiled code: every function
// records, for its first calls, which classes of object its first four arguments point to.
#pragma once
#include <ppc_recomp_shared.h>
#include <atomic>

struct McxTraceSlot {
    explicit McxTraceSlot(const char* name);
    const char* name;
    std::atomic<uint32_t> calls{0};
    std::atomic<uint32_t> vtable[4][6]{};      // per argument r3..r6: distinct vtables seen
    std::atomic<uint32_t> seen[4][6]{};
    McxTraceSlot* next;
};
void mcxTraceRecord(McxTraceSlot& slot, const PPCContext& ctx, const uint8_t* base);

#undef PPC_FUNC_PROLOGUE
#define PPC_FUNC_PROLOGUE()                                                                  \
    __builtin_assume(((size_t)base & 0x1F) == 0);                                            \
    {                                                                                        \
        static McxTraceSlot mcxSlot{__func__};                                               \
        if (mcxSlot.calls.load(std::memory_order_relaxed) < 2000) mcxTraceRecord(mcxSlot, ctx, base); \
    }
