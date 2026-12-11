// The PC graphics layer, at the level of 4J's render API (the Renderer object the game calls
// through RenderManager). Every slot is hooked: a slot with a Slot<N> specialisation below runs
// the PC implementation, every other slot still calls the game's own code.
// MCX_TRACE_RENDER=1 logs the first call of each slot.
#include "guest.h"
#include "gpu.h"
#include <atomic>
#include <mutex>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>
#include <algorithm>

#define STB_IMAGE_IMPLEMENTATION
#define STBI_ONLY_PNG
#include <stb_image.h>

using namespace mcx;

namespace {

bool traceRender() { static const bool on = getenv("MCX_TRACE_RENDER") != nullptr; return on; }

// Slot<N>::implemented marks a slot as reimplemented; run() then replaces the game's code.
template <int N> struct Slot { static constexpr bool implemented = false; static void run(PPCContext&) {} };

// ---- image loading (slots 58: from memory, 59: from a file): the console decodes through Direct3D/D3DX; here stb_image ----

// D3DXIMAGE_INFO: width, height, depth, mip levels, format, resource type, file format
constexpr uint32_t D3DFMT_A8R8G8B8 = 0x18280186, D3DRTYPE_TEXTURE = 3, D3DXIFF_PNG = 3;
constexpr uint32_t E_FAIL = 0x80004005;

// Decodes an image and gives the game a new buffer of A8R8G8B8 pixels (bytes A, R, G, B, as a
// locked console texture holds them), allocated on the guest heap.
uint32_t decodeImage(const uint8_t* bytes, size_t size, uint32_t info, uint32_t dataOut) {
    int w, h, n;
    uint8_t* rgba = stbi_load_from_memory(bytes, int(size), &w, &h, &n, 4);
    if (!rgba) return E_FAIL;
    uint32_t pixels = alloc(uint32_t(w * h * 4));
    uint8_t* dst = ptr(pixels);
    for (int i = 0; i < w * h; i++) {
        dst[i * 4 + 0] = rgba[i * 4 + 3];
        dst[i * 4 + 1] = rgba[i * 4 + 0];
        dst[i * 4 + 2] = rgba[i * 4 + 1];
        dst[i * 4 + 3] = rgba[i * 4 + 2];
    }
    stbi_image_free(rgba);
    if (info) {
        store32(info + 0, w); store32(info + 4, h); store32(info + 8, 1); store32(info + 12, 1);
        store32(info + 16, D3DFMT_A8R8G8B8); store32(info + 20, D3DRTYPE_TEXTURE); store32(info + 24, D3DXIFF_PNG);
    }
    store32(dataOut, pixels);
    return 0;
}

// LoadTextureData(path, ?, info*, data**): from a file
template <> struct Slot<59> {
    static constexpr bool implemented = true;
    static void run(PPCContext& ctx) {
        std::string guest = ctx.r4.u32 ? ptr<char>(ctx.r4.u32) : "", host;
        static std::atomic<bool> once;
        if (!once.exchange(true)) log("LoadTextureData: r4 \"%s\" r5 0x%08X r6 0x%08X r7 0x%08X", guest.c_str(), ctx.r5.u32, ctx.r6.u32, ctx.r7.u32);
        std::string bytes;
        if (resolveGamePath(guest, host))
            if (FILE* f = std::fopen(host.c_str(), "rb")) {
                char buf[65536]; size_t n;
                while ((n = std::fread(buf, 1, sizeof buf, f)) > 0) bytes.append(buf, n);
                std::fclose(f);
            }
        if (bytes.empty()) { log("LoadTextureData: cannot read \"%s\"", guest.c_str()); ctx.r3.u64 = E_FAIL; return; }
        ctx.r3.u64 = decodeImage(reinterpret_cast<const uint8_t*>(bytes.data()), bytes.size(), ctx.r6.u32, ctx.r7.u32);
    }
};

// LoadTextureData(data, size, info*, data**): from memory
template <> struct Slot<58> {
    static constexpr bool implemented = true;
    static void run(PPCContext& ctx) {
        static std::atomic<bool> once;
        if (!once.exchange(true)) log("LoadTextureData(memory): r4 0x%08X r5 0x%08X r6 0x%08X r7 0x%08X", ctx.r4.u32, ctx.r5.u32, ctx.r6.u32, ctx.r7.u32);
        ctx.r3.u64 = decodeImage(ptr(ctx.r4.u32), ctx.r5.u32, ctx.r6.u32, ctx.r7.u32);
    }
};

// ---- frames (slots 16, 17, 18, 31) ----
std::mutex gpuLock;                       // GPU commands are recorded by one thread at a time
uint32_t clearColour = 0xFF000000;        // ARGB, from SetClearColour

// Present()
template <> struct Slot<16> {
    static constexpr bool implemented = true;
    static void run(PPCContext&) { std::lock_guard g(gpuLock); gpu::present(); }
};
// Clear(flags: 1 depth, 2 colour, 4 stencil, rect*)
template <> struct Slot<17> {
    static constexpr bool implemented = true;
    static void run(PPCContext& ctx) {
        uint32_t flags = ctx.r4.u32, c = clearColour;
        float rgba[4] = {((c >> 16) & 0xFF) / 255.0f, ((c >> 8) & 0xFF) / 255.0f, (c & 0xFF) / 255.0f, (c >> 24) / 255.0f};
        std::lock_guard g(gpuLock);
        gpu::clear(flags & 2, flags & 1, flags & 4, rgba, 1.0f, 0);
    }
};
// SetClearColour(argb)
template <> struct Slot<18> {
    static constexpr bool implemented = true;
    static void run(PPCContext& ctx) { clearColour = ctx.r4.u32; }
};
// GetFrameCount()
template <> struct Slot<31> {
    static constexpr bool implemented = true;
    static void run(PPCContext& ctx) { ctx.r3.u64 = gpu::frameCount(); }
};

// ---- textures (slots 46-57, 62): a table of ids, each a Vulkan image ----
constexpr uint32_t MAX_TEXTURES = 512, VERTEX_SAMPLER = 16;
constexpr uint32_t RENDERER_DEFAULT_TEXTURE = 0x4080;   // Renderer field: id bound for "-1"

struct TextureEntry {
    bool used = false;
    gpu::Texture texture;
    uint32_t param = 0;           // filtering/addressing flags (TextureSetParam)
    uint32_t userValue = 0;       // slots 53/54
};
TextureEntry textures[MAX_TEXTURES];
int32_t bound[VERTEX_SAMPLER + 1];   // texture id per sampler stage, the last is the vertex texture

int32_t resolveId(PPCContext& ctx, int32_t id) {
    return id == -1 ? int32_t(load32(ctx.r3.u32 + RENDERER_DEFAULT_TEXTURE)) : id;
}
TextureEntry* entry(int32_t id) { return id >= 0 && id < int32_t(MAX_TEXTURES) && textures[id].used ? &textures[id] : nullptr; }

void logArgsOnce(const char* name, PPCContext& ctx, std::atomic<bool>& once) {
    if (!once.exchange(true))
        log("%s: r4 0x%X r5 0x%X r6 0x%X r7 0x%X r8 0x%X r9 0x%X", name, ctx.r4.u32, ctx.r5.u32, ctx.r6.u32, ctx.r7.u32, ctx.r8.u32, ctx.r9.u32);
}

// guest A8R8G8B8 pixels (bytes A, R, G, B) -> RGBA8
std::vector<uint8_t> toRgba(uint32_t guest, uint32_t w, uint32_t h) {
    std::vector<uint8_t> out(size_t(w) * h * 4);
    const uint8_t* src = ptr(guest);
    for (size_t i = 0; i < size_t(w) * h; i++) {
        out[i * 4 + 0] = src[i * 4 + 1]; out[i * 4 + 1] = src[i * 4 + 2];
        out[i * 4 + 2] = src[i * 4 + 3]; out[i * 4 + 3] = src[i * 4 + 0];
    }
    return out;
}

template <> struct Slot<46> { static constexpr bool implemented = true;      // TextureGetMax
    static void run(PPCContext& ctx) { ctx.r3.u64 = MAX_TEXTURES; } };
template <> struct Slot<47> { static constexpr bool implemented = true;      // TextureCreate() -> id
    static void run(PPCContext& ctx) {
        std::lock_guard g(gpuLock);
        for (uint32_t i = 0; i < MAX_TEXTURES; i++)
            if (!textures[i].used) { textures[i] = TextureEntry{}; textures[i].used = true; ctx.r3.u64 = i; return; }
        log("TextureCreate: all %u textures in use", MAX_TEXTURES);
        ctx.r3.u64 = uint64_t(-1);
    } };
template <> struct Slot<48> { static constexpr bool implemented = true;      // TextureFree(id)
    static void run(PPCContext& ctx) {
        std::lock_guard g(gpuLock);
        if (auto* e = entry(int32_t(ctx.r4.u32))) { gpu::destroyTexture(e->texture); *e = TextureEntry{}; }
    } };
template <> struct Slot<49> { static constexpr bool implemented = true;      // TextureBindSampler(stage, id)
    static void run(PPCContext& ctx) { if (ctx.r4.u32 < VERTEX_SAMPLER) bound[ctx.r4.u32] = resolveId(ctx, int32_t(ctx.r5.u32)); } };
template <> struct Slot<50> { static constexpr bool implemented = true;      // TextureBind(id)
    static void run(PPCContext& ctx) { bound[0] = resolveId(ctx, int32_t(ctx.r4.u32)); } };
template <> struct Slot<52> { static constexpr bool implemented = true;      // TextureBindVertex(id)
    static void run(PPCContext& ctx) { bound[VERTEX_SAMPLER] = resolveId(ctx, int32_t(ctx.r4.u32)); } };
template <> struct Slot<53> { static constexpr bool implemented = true;      // per-texture value of the bound texture
    static void run(PPCContext& ctx) { if (auto* e = entry(bound[0])) e->userValue = ctx.r4.u32; } };
template <> struct Slot<54> { static constexpr bool implemented = true;
    static void run(PPCContext& ctx) { auto* e = entry(bound[0]); ctx.r3.u64 = e ? e->userValue : 0; } };

// TextureData(width, height, data, level, format): level 0 creates the image
template <> struct Slot<55> { static constexpr bool implemented = true;
    static void run(PPCContext& ctx) {
        static std::atomic<bool> once; logArgsOnce("TextureData", ctx, once);
        uint32_t w = ctx.r4.u32, h = ctx.r5.u32, data = ctx.r6.u32, level = ctx.r7.u32;
        std::lock_guard g(gpuLock);
        auto* e = entry(bound[0]);
        if (!e || !w || !h) return;
        if (level == 0) {
            gpu::destroyTexture(e->texture);
            uint32_t levels = 1;                   // the game uploads further levels itself
            while ((std::max(w, h) >> levels) && levels < 5) levels++;
            e->texture = gpu::createTexture(w, h, levels);
        }
        if (data && level < e->texture.levels) {
            auto rgba = toRgba(data, w, h);
            gpu::uploadTexture(e->texture, level, 0, 0, w, h, rgba.data());
        }
    } };
// TextureSetParam(parameter, value)
template <> struct Slot<57> { static constexpr bool implemented = true;
    static void run(PPCContext& ctx) {
        static std::atomic<bool> once; logArgsOnce("TextureSetParam", ctx, once);
        if (auto* e = entry(bound[0])) e->param = (e->param & ~(0xFu << (ctx.r4.u32 * 4 % 32))) | ((ctx.r5.u32 & 0xF) << (ctx.r4.u32 * 4 % 32));
    } };
// TextureGetTexture(id): the console returns the Direct3D texture; any nonzero value means "exists"
template <> struct Slot<62> { static constexpr bool implemented = true;
    static void run(PPCContext& ctx) { auto* e = entry(int32_t(ctx.r4.u32)); ctx.r3.u64 = e && e->texture.image ? 0x7E000000 + ctx.r4.u32 : 0; } };

} // namespace

#define RENDER_SLOT(slot, address, name)                                                     \
    MCX_ORIGINAL(address);                                                                    \
    MCX_HOOK(address) {                                                                       \
        static std::atomic<bool> seen;                                                        \
        if (traceRender() && !seen.exchange(true))                                            \
            log("render: first " #name " (slot " #slot ")%s", Slot<slot>::implemented ? " [PC]" : ""); \
        if constexpr (Slot<slot>::implemented) Slot<slot>::run(ctx);                          \
        else __imp__sub_##address(ctx, base);                                                 \
    }
#include "render4j_slots.inc"
#undef RENDER_SLOT
