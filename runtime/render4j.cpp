// The PC graphics layer, at the level of 4J's render API (the Renderer object the game calls
// through RenderManager). Every slot is hooked; slots not reimplemented yet pass through to the
// game's own code. MCX_TRACE_RENDER=1 logs the first call of each slot.
#include "guest.h"
#include <atomic>
#include <cstdlib>

namespace {
bool traceRender() { static const bool on = getenv("MCX_TRACE_RENDER") != nullptr; return on; }
}

#define RENDER_SLOT(slot, address, name)                                                     \
    MCX_ORIGINAL(address);                                                                    \
    MCX_HOOK(address) {                                                                       \
        static std::atomic<bool> seen;                                                        \
        if (traceRender() && !seen.exchange(true)) mcx::log("render: first " #name " (slot " #slot ")"); \
        __imp__sub_##address(ctx, base);                                                      \
    }
#include "render4j_slots.inc"
#undef RENDER_SLOT
