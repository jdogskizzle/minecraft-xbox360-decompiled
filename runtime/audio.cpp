// Audio (XAudio render driver) imports. The audio library (Miles) registers a render driver
// client; the console calls its callback for every 256-sample frame (48 kHz, every 5.33 ms)
// and the client submits the mixed frame back. Here a guest thread runs the callback on that
// schedule, adjusted to keep a little audio queued, and the frames are played through SDL
// (discarded when there is no audio device).
#include "guest.h"
#include "thread.h"
#include <SDL3/SDL.h>
#include <atomic>
#include <cmath>
#include <algorithm>
#include <chrono>
#include <cstring>
#include <string>
#include <thread>

using namespace mcx;

namespace {
// up to four clients; the driver handle is 0x41550001 + index
constexpr uint32_t DRIVER_HANDLE = 0x41550001, MAX_CLIENTS = 4;
std::atomic<uint32_t> clientCallback[MAX_CLIENTS], clientContext[MAX_CLIENTS], clientCount;
std::atomic<bool> running;

// a frame: 6 channels (front left, front right, centre, LFE, back left, back right) of 256
// big-endian floats each, one channel after the other
constexpr int CHANNELS = 6, SAMPLES = 256, RATE = 48000, FRAME_BYTES = CHANNELS * SAMPLES * 4;
constexpr int QUEUE_LOW = 4, QUEUE_HIGH = 10;          // frames queued ahead: 21 to 53 ms
std::atomic<SDL_AudioStream*> output[MAX_CLIENTS];     // one per client; SDL mixes and downmixes

SDL_AudioStream* openOutput() {
    SDL_SetHint(SDL_HINT_AUDIO_DEVICE_SAMPLE_FRAMES, "512");
    SDL_AudioSpec spec{SDL_AUDIO_F32, CHANNELS, RATE};
    SDL_AudioStream* stream = nullptr;
    if (SDL_InitSubSystem(SDL_INIT_AUDIO))
        stream = SDL_OpenAudioDeviceStream(SDL_AUDIO_DEVICE_DEFAULT_PLAYBACK, &spec, nullptr, nullptr);
    if (stream) { SDL_ResumeAudioStreamDevice(stream); log("audio: playing through %s", SDL_GetCurrentAudioDriver()); }
    else log("audio: no output, frames are discarded (%s)", SDL_GetError());
    return stream;
}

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
                    // the device's clock is not ours: skip or add a frame as the queue drifts
                    int calls = 1;
                    if (SDL_AudioStream* stream = output[i]) {
                        int queued = SDL_GetAudioStreamQueued(stream) / FRAME_BYTES;
                        calls = queued >= QUEUE_HIGH ? 0 : queued < QUEUE_LOW ? 2 : 1;
                    }
                    for (int n = 0; n < calls; n++) {
                        t.ctx.r3.u64 = clientContext[i].load();
                        call(t.ctx, cb);
                    }
                }
        }
    }, false);
}
} // namespace

// XAudioRegisterRenderDriverClient(callback info* {callback, context}, driver*)
MCX_IMPORT(XAudioRegisterRenderDriverClient) {
    uint32_t i = clientCount;
    if (i >= MAX_CLIENTS) { ctx.r3.u64 = 0x8007000E; return; }       // E_OUTOFMEMORY
    // the callback receives a pointer to the registered context, not the context itself
    uint32_t argument = alloc(4);
    store32(argument, load32(ctx.r3.u32 + 4));
    clientContext[i] = argument; clientCallback[i] = load32(ctx.r3.u32);
    if (!output[i]) output[i] = openOutput();
    clientCount = i + 1;
    store32(ctx.r4.u32, DRIVER_HANDLE + i);
    log("audio render driver client %u: 0x%08X (context 0x%08X), frames every 5.33 ms",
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
MCX_IMPORT(XAudioSubmitRenderDriverFrame) {
    uint32_t i = ctx.r3.u32 - DRIVER_HANDLE, samples = ctx.r4.u32;
    ctx.r3.u64 = 0;
    SDL_AudioStream* stream = i < MAX_CLIENTS ? output[i].load() : nullptr;
    if (!stream || !samples) return;
    float frame[SAMPLES][CHANNELS];
    for (int c = 0; c < CHANNELS; c++)
        for (int n = 0; n < SAMPLES; n++) {
            uint32_t bits = load32(samples + (c * SAMPLES + n) * 4);
            std::memcpy(&frame[n][c], &bits, 4);
        }
    SDL_PutAudioStreamData(stream, frame, sizeof frame);
}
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
