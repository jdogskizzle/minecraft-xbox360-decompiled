// Force-included when building the harness variant of the recompiled code (MCX_HARNESS_BUILD=1):
// while the test harness has mocking switched on for this thread, a call into a game function
// is recorded and answered with a canned value instead of running (runtime/harness.cpp).
#pragma once
// an indirect call (bctrl) through a garbage vtable must not crash the test: see callIndirect
#define PPC_CALL_INDIRECT_FUNC(x) ::mcx::harness::callIndirect(ctx, base, uint32_t(x))
#include <ppc_recomp_shared.h>

namespace mcx::harness {
extern thread_local void* mock;                                           // null unless mocking is on
bool mockCall(const char* function, PPCContext& ctx, uint8_t* base);      // true: answered, do not run
void callIndirect(PPCContext& ctx, uint8_t* base, uint32_t target);        // calls target if it is a function, else answers it like a mocked call
}

#undef PPC_FUNC_PROLOGUE
#define PPC_FUNC_PROLOGUE()                                                                  \
    __builtin_assume(((size_t)base & 0x1F) == 0);                                            \
    if (__builtin_expect(::mcx::harness::mock != nullptr, 0) && ::mcx::harness::mockCall(__func__, ctx, base)) return;
