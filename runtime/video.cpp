// Display (Vd*) imports. Direct3D registers a graphics interrupt callback; the console calls it
// on every vertical blank, and titles pace their frames on it. Here a guest thread calls it at
// 60 Hz with the vblank source (0).
#include "guest.h"
#include "thread.h"
#include <atomic>
#include <chrono>
#include <thread>

using namespace mcx;

namespace {
std::atomic<uint32_t> interruptCallback, interruptContext;
std::atomic<bool> vblankRunning;

void startVblank() {
    if (vblankRunning.exchange(true)) return;
    startHostThread([] {
        static GuestThread t;
        setupThread(t, 0x10000);
        setCurrentThread(&t);
        auto next = std::chrono::steady_clock::now();
        for (;;) {
            next += std::chrono::microseconds(16667);
            std::this_thread::sleep_until(next);
            if (uint32_t cb = interruptCallback.load()) {
                t.ctx.r3.u64 = 0;                         // interrupt source: vertical blank
                t.ctx.r4.u64 = interruptContext.load();
                call(t.ctx, cb);
            }
        }
    }, false);
}
} // namespace

// VdSetGraphicsInterruptCallback(callback, context)
MCX_IMPORT(VdSetGraphicsInterruptCallback) {
    interruptCallback = ctx.r3.u32; interruptContext = ctx.r4.u32;
    log("graphics interrupt callback 0x%08X (context 0x%08X): vblank at 60 Hz", ctx.r3.u32, ctx.r4.u32);
    startVblank();
}
