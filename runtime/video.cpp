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

// ---- the GPU command ring buffer ----
// Direct3D still writes some commands into the console GPU's ring buffer (state calls the PC
// renderer lets run). Nothing executes them, so the "GPU" consumes the ring at once: the read
// pointer it writes back always equals the write pointer Direct3D publishes in the CP_RB_WPTR
// register (memory mapped at 0x7FC80000 + 0x1C5 * 4). Otherwise the ring fills and Direct3D
// waits for space forever. Likewise every fence Direct3D issues is reported as completed.
namespace {
constexpr uint32_t GPU_REGISTERS = 0x7FC80000, CP_RB_WPTR = 0x1C5;
// TU75: the RenderManager global (4J Renderer; its field +4 is the Direct3D device) and the
// device's fence fields
constexpr uint32_t RENDER_MANAGER = 0x82CE4D40, DEVICE_FENCE_WRITEBACK = 0x2B10, DEVICE_FENCE_ISSUED = 0x2B1C;
std::atomic<uint32_t> readPointerWriteBack;
std::atomic<bool> ringRunning;
}

// VdInitializeRingBuffer(base, log2 size)
MCX_IMPORT(VdInitializeRingBuffer) {
    log("GPU ring buffer at 0x%08X (2^%u bytes): consumed immediately", ctx.r3.u32, ctx.r4.u32);
}

// VdEnableRingBufferRPtrWriteBack(address, log2 block size)
MCX_IMPORT(VdEnableRingBufferRPtrWriteBack) {
    readPointerWriteBack = ctx.r3.u32;
    if (ringRunning.exchange(true)) return;
    std::thread([] {
        for (;;) {
            if (uint32_t wb = readPointerWriteBack.load()) store32(wb, load32(GPU_REGISTERS + CP_RB_WPTR * 4));
            // fences: Direct3D waits until the GPU's completed-fence value (written by the GPU to
            // the address at device+0x2B10) reaches the fence it issued last (device+0x2B1C)
            if (uint32_t renderer = load32(RENDER_MANAGER))
                if (uint32_t device = load32(renderer + 4))
                    if (uint32_t done = load32(device + DEVICE_FENCE_WRITEBACK))
                        store32(done, load32(device + DEVICE_FENCE_ISSUED));
            std::this_thread::sleep_for(std::chrono::microseconds(500));
        }
    }).detach();
}
