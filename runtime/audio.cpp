// Audio (XAudio render driver) imports. The audio library (Miles) registers a render driver
// client; the console calls its callback for every 256-sample frame (48 kHz, every 5.33 ms)
// and the client submits the mixed frame back. Here a guest thread runs the callback on that
// schedule; submitted frames are discarded until audio output exists.
#include "guest.h"
#include "thread.h"
#include <atomic>
#include <chrono>
#include <string>
#include <thread>

using namespace mcx;

namespace {
// up to four clients; the driver handle is 0x41550001 + index
constexpr uint32_t DRIVER_HANDLE = 0x41550001, MAX_CLIENTS = 4;
std::atomic<uint32_t> clientCallback[MAX_CLIENTS], clientContext[MAX_CLIENTS], clientCount;
std::atomic<bool> running;

void startRenderDriver() {
    if (running.exchange(true)) return;
    startHostThread([] {
        static GuestThread t;
        setupThread(t, 0x10000);
        setCurrentThread(&t);
        auto next = std::chrono::steady_clock::now();
        const auto frame = std::chrono::nanoseconds(1000000000ll * 256 / 48000);
        while (running) {
            next += frame;
            std::this_thread::sleep_until(next);
            for (uint32_t i = 0; i < clientCount; i++)
                if (uint32_t cb = clientCallback[i].load()) {
                    t.ctx.r3.u64 = clientContext[i].load();
                    call(t.ctx, cb);
                }
        }
    }, false);
}
} // namespace

// XAudioRegisterRenderDriverClient(callback info* {callback, context}, driver*)
MCX_IMPORT(XAudioRegisterRenderDriverClient) {
    uint32_t i = clientCount;
    if (i >= MAX_CLIENTS) { ctx.r3.u64 = 0x8007000E; return; }       // E_OUTOFMEMORY
    clientContext[i] = load32(ctx.r3.u32 + 4); clientCallback[i] = load32(ctx.r3.u32);
    clientCount = i + 1;
    store32(ctx.r4.u32, DRIVER_HANDLE + i);
    log("audio render driver client %u: 0x%08X (context 0x%08X), frames every 5.33 ms, output discarded",
        i, clientCallback[i].load(), clientContext[i].load());
    startRenderDriver();
    ctx.r3.u64 = 0;
}
MCX_IMPORT(XAudioUnregisterRenderDriverClient) {
    uint32_t i = ctx.r3.u32 - DRIVER_HANDLE;
    if (i < MAX_CLIENTS) clientCallback[i] = 0;
    ctx.r3.u64 = 0;
}
// XAudioSubmitRenderDriverFrame(driver, samples*): 256 samples x 6 channels
MCX_IMPORT(XAudioSubmitRenderDriverFrame) { ctx.r3.u64 = 0; }
// XAudioGetSpeakerConfig(config*): stereo
MCX_IMPORT(XAudioGetSpeakerConfig) { store32(ctx.r3.u32, 0x00010001); ctx.r3.u64 = 0; }
// XAudioGetVoiceCategoryVolume(category, volume* (float)): full volume
MCX_IMPORT(XAudioGetVoiceCategoryVolume) { store32(ctx.r4.u32, 0x3F800000); ctx.r3.u64 = 0; }
MCX_IMPORT(XAudioEnableDucker) { ctx.r3.u64 = 0; }

// Music stream opening (TU75 82621000, run on a thread; -1 makes the game retry at once, with a
// new thread each time): log the first failures, so sessions record why.
MCX_ORIGINAL(82621000);
MCX_HOOK(82621000) {
    uint32_t self = ctx.r3.u32;
    std::string path = ptr<char>(self + 0x1B8);
    __imp__sub_82621000(ctx, base);
    static std::atomic<int> failures;
    if (ctx.r3.u32 != 0 && failures++ < 5) log("music stream open failed: \"%s\" (the game retries)", path.c_str());
}
