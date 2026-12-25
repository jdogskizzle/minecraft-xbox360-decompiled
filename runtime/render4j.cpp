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
#include <unordered_map>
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
thread_local uint32_t clearColour = 0xFF000000;        // ARGB, from SetClearColour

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
    uint8_t sampling = 0;         // clamp u, clamp v, linear min, linear mag (TextureSetParam)
    uint32_t userValue = 0;       // slots 53/54
};
TextureEntry textures[MAX_TEXTURES];
// Render state and bindings are per thread: other threads (chunk builders recording display
// lists, texture loading) set state that on the console goes into their command buffers, not
// into the state the drawing thread uses.
thread_local int32_t bound[VERTEX_SAMPLER + 1];   // texture id per sampler stage, the last is the vertex texture
// the texture that data and parameter calls act on: the last bound to stage 0 or as the vertex
// texture (the console keeps both in the same field)
thread_local int32_t current;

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
    static void run(PPCContext& ctx) { if (ctx.r4.u32 < VERTEX_SAMPLER) bound[ctx.r4.u32] = resolveId(ctx, int32_t(ctx.r5.u32));
        if (ctx.r4.u32 == 0) current = bound[0]; } };
template <> struct Slot<50> { static constexpr bool implemented = true;      // TextureBind(id)
    static void run(PPCContext& ctx) { current = bound[0] = resolveId(ctx, int32_t(ctx.r4.u32)); } };
template <> struct Slot<52> { static constexpr bool implemented = true;      // TextureBindVertex(id)
    static void run(PPCContext& ctx) { current = bound[VERTEX_SAMPLER] = resolveId(ctx, int32_t(ctx.r4.u32)); } };
template <> struct Slot<53> { static constexpr bool implemented = true;      // per-texture value of the bound texture
    static void run(PPCContext& ctx) { if (auto* e = entry(current)) e->userValue = ctx.r4.u32; } };
template <> struct Slot<54> { static constexpr bool implemented = true;
    static void run(PPCContext& ctx) { auto* e = entry(current); ctx.r3.u64 = e ? e->userValue : 0; } };

// TextureData(width, height, data, level, format): level 0 creates the image
template <> struct Slot<55> { static constexpr bool implemented = true;
    static void run(PPCContext& ctx) {
        static std::atomic<bool> once; logArgsOnce("TextureData", ctx, once);
        uint32_t w = ctx.r4.u32, h = ctx.r5.u32, data = ctx.r6.u32, level = ctx.r7.u32;
        std::lock_guard g(gpuLock);
        auto* e = entry(current);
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
// TextureDataUpdate(x, y, width, height, data, level): a region of the bound texture (animated
// blocks, the lightmap every tick)
template <> struct Slot<56> { static constexpr bool implemented = true;
    static void run(PPCContext& ctx) {
        static std::atomic<bool> once; logArgsOnce("TextureDataUpdate", ctx, once);
        uint32_t x = ctx.r4.u32, y = ctx.r5.u32, w = ctx.r6.u32, h = ctx.r7.u32, data = ctx.r8.u32, level = ctx.r9.u32;
        std::lock_guard g(gpuLock);
        auto* e = entry(current);
        if (!e || !e->texture.image || !data || !w || !h || level >= e->texture.levels) return;
        uint32_t lw = std::max(1u, e->texture.width >> level), lh = std::max(1u, e->texture.height >> level);
        if (x + w > lw || y + h > lh) return;
        auto rgba = toRgba(data, w, h);
        gpu::uploadTexture(e->texture, level, x, y, w, h, rgba.data());
    } };
// TextureSetParam(parameter, value): 1 minification and 2 magnification filter (1: linear),
// 3 wrap u and 4 wrap v (0: clamp)
template <> struct Slot<57> { static constexpr bool implemented = true;
    static void run(PPCContext& ctx) {
        auto* e = entry(current);
        uint32_t param = ctx.r4.u32, value = ctx.r5.u32;
        if (!e || param < 1 || param > 4) return;
        static constexpr uint8_t BIT[5] = {0, 4, 8, 1, 2};
        bool set = param <= 2 ? value == 1 : value == 0;
        e->sampling = set ? e->sampling | BIT[param] : e->sampling & ~BIT[param];
    } };
// TextureGetTexture(id): the console returns the Direct3D texture; any nonzero value means "exists"
template <> struct Slot<62> { static constexpr bool implemented = true;
    static void run(PPCContext& ctx) { auto* e = entry(int32_t(ctx.r4.u32)); ctx.r3.u64 = e && e->texture.image ? 0x7E000000 + ctx.r4.u32 : 0; } };

// ---- render state (slots 66-77, 95): captured for the PC renderer; the game's own code still
// runs too, so 4J's bookkeeping (saved and restored states) stays as on the console ----
thread_local gpu::DrawState drawState = [] { gpu::DrawState s; s.depthTest = true; s.depthWrite = true; s.depthFunc = 3; return s; }();
thread_local bool alphaTest = false;
thread_local float alphaRef = 0.0f;
thread_local uint32_t alphaFunc = 7;
thread_local bool depthOnly = false;       // between the pre-pass calls: no colour writes

#define STATE_SLOT(N, ADDRESS, BODY)                                                         \
    template <> struct Slot<N> {                                                             \
        static constexpr bool implemented = true;                                            \
        static void run(PPCContext& ctx) { BODY; PPCContext c = ctx; __imp__sub_##ADDRESS(c, g_base); } \
    };
MCX_ORIGINAL(82A19710); MCX_ORIGINAL(82A19768); MCX_ORIGINAL(82A197B0); MCX_ORIGINAL(82A19840);
MCX_ORIGINAL(82A198D8); MCX_ORIGINAL(82A19920); MCX_ORIGINAL(82A19998); MCX_ORIGINAL(82A19AE8); MCX_ORIGINAL(82A19B78);
MCX_ORIGINAL(82A19BD0); MCX_ORIGINAL(82A19C28); MCX_ORIGINAL(82A1A9C0); MCX_ORIGINAL(82A1AD88); MCX_ORIGINAL(82A0B928); MCX_ORIGINAL(82A0B988);
// Which state each slot sets was confirmed from the GPU register its Direct3D setter writes.
STATE_SLOT(66, 82A19710, drawState.depthWrite = ctx.r4.u8 != 0)                             // StateSetDepthMask
STATE_SLOT(67, 82A19768, drawState.blend = ctx.r4.u8 != 0)                                  // StateSetBlendEnable
STATE_SLOT(68, 82A197B0, (drawState.srcBlend = ctx.r4.u32, drawState.dstBlend = ctx.r5.u32))   // StateSetBlendFunc
STATE_SLOT(70, 82A19840, (alphaFunc = ctx.r4.u32, alphaRef = float(ctx.f1.f64)))              // StateSetAlphaFunc(func, ref)
STATE_SLOT(71, 82A198D8, drawState.depthFunc = ctx.r4.u32)                                  // StateSetDepthFunc
STATE_SLOT(72, 82A19920, drawState.cull = ctx.r4.u8 != 0)                                   // StateSetFaceCull
STATE_SLOT(73, 82A19998, drawState.frontClockwise = ctx.r4.u8 == 0)                         // StateSetFaceCullCW
STATE_SLOT(75, 82A19AE8, drawState.colourMask = (ctx.r4.u8 ? 1 : 0) | (ctx.r5.u8 ? 2 : 0) | (ctx.r6.u8 ? 4 : 0) | (ctx.r7.u8 ? 8 : 0))
STATE_SLOT(76, 82A19B78, drawState.depthTest = ctx.r4.u8 != 0)                              // StateSetDepthTestEnable
STATE_SLOT(77, 82A19BD0, alphaTest = ctx.r4.u8 != 0)                                        // StateSetAlphaTestEnable
STATE_SLOT(29, 82A0B928, depthOnly = true)                                                   // depth-only pre-pass start
STATE_SLOT(30, 82A0B988, depthOnly = false)                                                  // and end
STATE_SLOT(78, 82A19C28, (drawState.slopeBias = float(ctx.f1.f64), drawState.depthBias = float(ctx.f2.f64)))   // StateSetDepthSlopeAndBias
STATE_SLOT(95, 82A1A9C0, (drawState.viewport[0] = float(ctx.r4.u32), drawState.viewport[1] = float(ctx.r5.u32), \
                          drawState.viewport[2] = float(ctx.r6.u32), drawState.viewport[3] = float(ctx.r7.u32)))   // StateSetViewport
STATE_SLOT(98, 82A1AD88, (drawState.stencil = true, drawState.stencilFunc = ctx.r4.u32, drawState.stencilRef = ctx.r5.u8, \
                          drawState.stencilReadMask = ctx.r6.u8, drawState.stencilWriteMask = ctx.r7.u8))   // StateSetStencil
#undef STATE_SLOT

// ---- draws (slot 33) ----
// Renderer field: the Direct3D device; its shadow copies of the shader constants
constexpr uint32_t RENDERER_DEVICE = 0x4, DEVICE_VS_CONSTANTS = 0x780, DEVICE_PS_CONSTANTS = 0x1780;
// per-thread 4J render context: its first field is the device commands go to (a command
// buffer's while one is being recorded)
MCX_ORIGINAL(82A09F08);                 // returns the calling thread's render context
MCX_ORIGINAL(82A1D9F8);                 // per-draw setup: shaders, matrices and constants into the device
MCX_ORIGINAL(82A1ED58);                 // slot 113
MCX_ORIGINAL(82A1D520);                 // slot 12: MatrixGet

uint32_t renderContext(PPCContext& ctx) { PPCContext c = ctx; __imp__sub_82A09F08(c, g_base); return c.r3.u32; }

float bigFloat(uint32_t a) { uint32_t u = load32(a); float f; std::memcpy(&f, &u, 4); return f; }
uint32_t floatBits(float f) { uint32_t u; std::memcpy(&u, &f, 4); return u; }

// vertex shader mode per vertex shader (see shaders/mcx.vert)
int vertexMode(uint32_t shader) {
    switch (shader) {
    case 2: return 1;
    case 4: return 4; case 5: return 6; case 6: return 7; case 7: return 5;
    case 8: return 8; case 9: return 9;    // skinned entity models
    default: return 0;                // 0, 3 (texgen, approximated)
    }
}
// render context: the lighting switch, which moves formats 0 and 8 to their lit shaders, and the
// bone matrices (4 registers each) queued for the next display list
constexpr uint32_t CONTEXT_LIGHTING = 0x1068, CONTEXT_BONE_COUNT = 0x12F8, CONTEXT_BONES = 0x1300;
constexpr uint32_t BONE_REGISTER = 37, BONE_REGISTERS = 192;

gpu::Vertex convert(uint32_t format, uint32_t v) {
    gpu::Vertex o{};
    o.colour[0] = o.colour[1] = o.colour[2] = o.colour[3] = 255;
    // vertex colours are stored as bytes R, G, B, A (the 4J shaders swizzle the D3DCOLOR fetch back)
    auto rgba = [&](uint32_t a) { for (int i = 0; i < 4; i++) o.colour[i] = load8(a + i); };
    switch (format) {
    case 0: case 2: case 3: case 8: case 9:            // 32 bytes: position, uv, colour, normal, lightmap
        for (int i = 0; i < 3; i++) o.position[i] = bigFloat(v + i * 4);
        o.texCoord[0] = bigFloat(v + 12); o.texCoord[1] = bigFloat(v + 16);
        rgba(v + 20);
        // a 32-bit attribute: x, y, z are bytes 3, 2, 1 and byte 0 is the bone index (formats 8, 9)
        for (int i = 0; i < 4; i++) o.normal[i] = int8_t(load8(v + 27 - i));
        // the console GPU swaps vertex data in 32-bit units, so a SHORT2's x is the second
        // short in memory: u = block light, v = sky light
        o.lightmap[0] = int16_t(load16(v + 30)); o.lightmap[1] = int16_t(load16(v + 28));
        break;
    case 4: case 5: case 6:                            // 8 bytes: x, y
        o.position[0] = bigFloat(v); o.position[1] = bigFloat(v + 4);
        break;
    case 7:                                            // 20 bytes: x, y, uv, colour
        o.position[0] = bigFloat(v); o.position[1] = bigFloat(v + 4);
        o.texCoord[0] = bigFloat(v + 8); o.texCoord[1] = bigFloat(v + 12);
        rgba(v + 16);
        break;
    }
    return o;
}

constexpr uint32_t STRIDES[10] = {32, 8, 32, 32, 8, 8, 8, 20, 32, 32};

// Format 1, the compact terrain format (packed by TU75 82848CA8), 8 bytes per vertex in quads:
//   w0: vertex 0: bits 30-16 cell offset (x, y, z, 5 bits each); vertices 1, 2, 3: texture u
//       minimum, v minimum and (u extent << 8 | v extent) in bits 31-16, in 1/4096 units.
//       bits 15-8 x, bits 7-0 y, in 1/128 block from the cell offset
//   w1: bits 31-24 z, 23-16 lightmap (block nibble, sky nibble), 15-4 colour RGB444,
//       2 explicit texture coordinates, 1 right edge (u maximum), 0 bottom edge (v maximum)
// Positions are (cell + fraction) - 16 blocks. A quad with explicit coordinates is followed by
// four 8-byte records whose second word is u << 16 | v.
std::vector<gpu::Vertex> decodeCompact(uint32_t data, uint32_t count) {
    std::vector<gpu::Vertex> out;
    out.reserve(count);
    for (uint32_t i = 0; i + 4 <= count;) {
        uint32_t w0[4], w1[4];
        for (int k = 0; k < 4; k++) { w0[k] = load32(data + (i + k) * 8); w1[k] = load32(data + (i + k) * 8 + 4); }
        bool explicitUv = w1[0] & 4;
        if (explicitUv && i + 8 > count) break;
        float cell[3] = {float((w0[0] >> 26) & 31), float((w0[0] >> 21) & 31), float((w0[0] >> 16) & 31)};
        uint32_t uMin = w0[1] >> 16, vMin = w0[2] >> 16, uExtent = w0[3] >> 24, vExtent = (w0[3] >> 16) & 0xFF;
        for (int k = 0; k < 4; k++) {
            gpu::Vertex v{};
            v.position[0] = cell[0] + ((w0[k] >> 8) & 0xFF) / 128.0f - 16.0f;
            v.position[1] = cell[1] + (w0[k] & 0xFF) / 128.0f - 16.0f;
            v.position[2] = cell[2] + (w1[k] >> 24) / 128.0f - 16.0f;
            uint32_t u, t;
            if (explicitUv) { uint32_t uv = load32(data + (i + 4 + k) * 8 + 4); u = uv >> 16; t = uv & 0xFFFF; }
            else { u = uMin + ((w1[k] & 2) ? uExtent : 0); t = vMin + ((w1[k] & 1) ? vExtent : 0); }
            v.texCoord[0] = u / 4096.0f; v.texCoord[1] = t / 4096.0f;
            v.colour[0] = uint8_t(((w1[k] >> 12) & 15) * 17);
            v.colour[1] = uint8_t(((w1[k] >> 8) & 15) * 17);
            v.colour[2] = uint8_t(((w1[k] >> 4) & 15) * 17);
            v.colour[3] = 255;
            uint32_t light = (w1[k] >> 16) & 0xFF;
            v.lightmap[0] = int16_t(light & 0xF0); v.lightmap[1] = int16_t((light & 0x0F) << 4);   // block, sky
            out.push_back(v);
        }
        i += explicitUv ? 8 : 4;
    }
    return out;
}

// all vertices of a draw in the host layout
std::vector<gpu::Vertex> convertAll(uint32_t format, uint32_t data, uint32_t count) {
    if (format == 1) return decodeCompact(data, count);
    std::vector<gpu::Vertex> v(count);
    for (uint32_t i = 0; i < count; i++) v[i] = convert(format, data + i * STRIDES[format]);
    return v;
}

// D3D primitive types -> vertex lists the PC renderer draws
std::vector<gpu::Vertex> assemble(uint32_t prim, const std::vector<gpu::Vertex>& in, VkPrimitiveTopology& topo) {
    topo = VK_PRIMITIVE_TOPOLOGY_TRIANGLE_LIST;
    std::vector<gpu::Vertex> out;
    switch (prim) {
    case 1: topo = VK_PRIMITIVE_TOPOLOGY_POINT_LIST; return in;
    case 2: topo = VK_PRIMITIVE_TOPOLOGY_LINE_LIST; return in;
    case 3: topo = VK_PRIMITIVE_TOPOLOGY_LINE_STRIP; return in;
    case 6: topo = VK_PRIMITIVE_TOPOLOGY_TRIANGLE_STRIP; return in;
    case 5:                                            // fan
        for (size_t i = 2; i < in.size(); i++) { out.push_back(in[0]); out.push_back(in[i - 1]); out.push_back(in[i]); }
        return out;
    case 13:                                           // quad list
        for (size_t i = 0; i + 3 < in.size(); i += 4) {
            const gpu::Vertex* q = &in[i];
            for (int k : {0, 1, 2, 0, 2, 3}) out.push_back(q[k]);
        }
        return out;
    case 8:                                            // rectangle list: three corners, the fourth derived
        for (size_t i = 0; i + 2 < in.size(); i += 3) {
            gpu::Vertex d = in[i + 2];
            for (int c = 0; c < 3; c++) d.position[c] = in[i + 1].position[c] + in[i + 2].position[c] - in[i].position[c];
            for (int c = 0; c < 2; c++) d.texCoord[c] = in[i + 1].texCoord[c] + in[i + 2].texCoord[c] - in[i].texCoord[c];
            for (const gpu::Vertex& x : {in[i], in[i + 1], in[i + 2], in[i + 2], in[i + 1], d}) out.push_back(x);
        }
        return out;
    default: return in;                                // 4: triangle list
    }
}

// A display-list draw. The console records the "local" matrix (stack 3, vertex constants c8-c11:
// e.g. each chunk's position) into the list with the draw, so it is captured at record time.
struct Recorded { uint32_t format, psType; VkPrimitiveTopology topology; gpu::Mesh mesh; float local[16]; };
constexpr uint32_t LOCAL_MATRIX_STACK = 3, LOCAL_MATRIX_REGISTER = 8;
std::mutex listLock;
std::unordered_map<int32_t, std::vector<Recorded>> lists;
int32_t nextList = 1;
thread_local int32_t recordingList = -1;
// As on the console, a new recording takes the place of the old one only when it is finished, or, in deferred mode, when that
// ends: a section of the world is rebuilt while it is drawn, and its solid part and its water change together.
thread_local std::vector<Recorded> recording;
thread_local bool deferred = false;
thread_local std::vector<std::pair<int32_t, std::vector<Recorded>>> finished;          // in deferred mode

void drawConverted(PPCContext& ctx, uint32_t prim, uint32_t format, uint32_t psType,
                   const Recorded* recorded, uint32_t data, uint32_t count);

// releases a display list's GPU meshes (gpuLock then listLock)
void freeList(std::vector<Recorded>& list) {
    for (auto& r : list) gpu::freeMesh(r.mesh);
    list.clear();
}

// DrawVertices(primitive, count, data, vertex format, pixel shader type)
template <> struct Slot<33> {
    static constexpr bool implemented = true;
    static void run(PPCContext& ctx) {
        uint32_t self = ctx.r3.u32, prim = ctx.r4.u32, count = ctx.r5.u32, data = ctx.r6.u32,
                 format = ctx.r7.u32, psType = ctx.r8.u32;
        static std::atomic<bool> once; logArgsOnce("DrawVertices", ctx, once);
        uint32_t device = load32(self + RENDERER_DEVICE), context = renderContext(ctx);
        if (format >= 10 || !count || !data) {
            static std::atomic<bool> warned;
            if (!warned.exchange(true)) log("DrawVertices: vertex format %u not supported yet", format);
            return;
        }
        if (recordingList >= 0) {                     // inside CBuffStart/CBuffEnd: record, don't draw
            Recorded r{format, psType, VK_PRIMITIVE_TOPOLOGY_TRIANGLE_LIST, {}, {}};
            {
                PPCContext m = ctx; m.r4.u64 = LOCAL_MATRIX_STACK; __imp__sub_82A1D520(m, g_base);   // MatrixGet
                for (int i = 0; i < 16; i++) r.local[i] = bigFloat(m.r3.u32 + i * 4);
            }
            auto vertices = assemble(prim, convertAll(format, data, count), r.topology);
            std::lock_guard g(gpuLock);
            r.mesh = gpu::createMesh(vertices.data(), uint32_t(vertices.size()));
            recording.push_back(r);
            return;
        }
        (void)device; (void)context;
        drawConverted(ctx, prim, format, psType, nullptr, data, count);
    }
};

// draws converted or guest vertices with the current state, constants and textures
// draws guest vertices, or a recorded display-list mesh, with the current state and constants
void drawConverted(PPCContext& ctx, uint32_t prim, uint32_t format, uint32_t psType,
                   const Recorded* recorded, uint32_t data, uint32_t count) {
        uint32_t self = ctx.r3.u32, device = load32(self + RENDERER_DEVICE), context = renderContext(ctx);
        uint32_t shader = format;
        if (load8(context + CONTEXT_LIGHTING)) shader = format == 0 ? 2 : format == 8 ? 9 : format;
        // the game's own per-draw setup puts shaders, matrices and constants into the device
        { PPCContext c = ctx; c.r4.u64 = format; c.r5.u64 = psType; __imp__sub_82A1D9F8(c, g_base); }
        PPCContext c = ctx; c.r4.u64 = psType; __imp__sub_82A1ED58(c, g_base);
        uint32_t ps = c.r3.u32;

        gpu::Constants k{};
        for (int r = 0; r < int(BONE_REGISTER + BONE_REGISTERS); r++) for (int i = 0; i < 4; i++) k.vs[r][i] = bigFloat(device + DEVICE_VS_CONSTANTS + r * 16 + i * 4);
        for (int r = 0; r < 16; r++) for (int i = 0; i < 4; i++) k.ps[r][i] = bigFloat(device + DEVICE_PS_CONSTANTS + r * 16 + i * 4);
        if (recorded) std::memcpy(k.vs[LOCAL_MATRIX_REGISTER], recorded->local, sizeof recorded->local);
        k.mode[0] = vertexMode(shader); k.mode[1] = int32_t(ps);
        k.mode[2] = alphaTest && alphaFunc != 7; k.alphaRef[0] = alphaRef;
        {
            static std::atomic<uint32_t> seen;
            if (ps < 32 && !(seen.fetch_or(1u << ps) & (1u << ps))) log("pixel shader %u first used (format %u)", ps, format);
        }

        gpu::DrawState st = drawState;
        if (depthOnly) st.colourMask = 0;
        std::vector<gpu::Vertex> list;
        if (recorded) st.topology = recorded->topology;
        else list = assemble(prim, convertAll(format, data, count), st.topology);
        std::lock_guard g(gpuLock);
        auto* d = entry(bound[0]);
        auto* l = entry(bound[VERTEX_SAMPLER]);
        const gpu::Texture* dt = d ? &d->texture : nullptr, *lt = l ? &l->texture : nullptr;
        st.sampling = d ? d->sampling : 0;
        st.vertexSampling = l ? l->sampling : 0;
        if (recorded) gpu::drawMesh(st, k, recorded->mesh, dt, lt);
        else gpu::draw(st, k, list.data(), uint32_t(list.size()), dt, lt);
}

MCX_ORIGINAL(82A1D0E0);                 // slot 2: MatrixMode
MCX_ORIGINAL(82A1D110);                 // slot 3: MatrixSetIdentity

// ---- command buffers (display lists, slots 36-45): recorded draws replayed by CBuffCall ----
template <> struct Slot<36> { static constexpr bool implemented = true;     // CBuffCreate(count) -> first id
    static void run(PPCContext& ctx) {
        std::lock_guard g(listLock);
        int32_t first = nextList; nextList += int32_t(ctx.r4.u32 ? ctx.r4.u32 : 1);
        for (int32_t i = first; i < nextList; i++) lists[i];
        ctx.r3.u64 = uint32_t(first);
    } };
template <> struct Slot<37> { static constexpr bool implemented = true;     // CBuffDelete(first, count)
    static void run(PPCContext& ctx) {
        std::lock_guard g(gpuLock); std::lock_guard l(listLock);
        for (uint32_t i = 0; i < ctx.r5.u32; i++) {
            auto it = lists.find(int32_t(ctx.r4.u32 + i));
            if (it != lists.end()) { freeList(it->second); lists.erase(it); }
        }
    } };
// the thread's matrix mode, as the original CBuffStart/CBuffEnd set it: recording writes the
// local matrix (stack 3), reset to identity; afterwards back to the modelview stack
void matrixMode(PPCContext& ctx, uint32_t mode, bool identity) {
    PPCContext m = ctx; m.r4.u64 = mode; __imp__sub_82A1D0E0(m, g_base);       // MatrixMode
    if (identity) { m = ctx; __imp__sub_82A1D110(m, g_base); }                 // MatrixSetIdentity
}

template <> struct Slot<38> { static constexpr bool implemented = true;     // CBuffStart(id)
    static void run(PPCContext& ctx) {
        matrixMode(ctx, LOCAL_MATRIX_STACK, true);
        recordingList = int32_t(ctx.r4.u32);
        std::lock_guard g(gpuLock);
        freeList(recording);                     // what an unfinished one left
    } };
template <> struct Slot<39> { static constexpr bool implemented = true;     // CBuffClear(id)
    static void run(PPCContext& ctx) {
        std::lock_guard g(gpuLock); std::lock_guard l(listLock);
        auto it = lists.find(int32_t(ctx.r4.u32));
        if (it != lists.end()) freeList(it->second);
    } };
template <> struct Slot<40> { static constexpr bool implemented = true;     // CBuffSize(id; -1: all) -> bytes
    static void run(PPCContext& ctx) {
        std::lock_guard g(listLock);
        size_t bytes = 0;
        for (auto& [id, list] : lists)
            if (int32_t(ctx.r4.u32) == -1 || id == int32_t(ctx.r4.u32))
                for (auto& r : list) bytes += size_t(r.mesh.count) * STRIDES[r.format];
        ctx.r3.u64 = uint32_t(bytes);
    } };
void replaceList(int32_t id, std::vector<Recorded>& with) {          // under gpuLock and listLock
    std::vector<Recorded>& list = lists[id];
    freeList(list);
    list.swap(with);
}
template <> struct Slot<41> { static constexpr bool implemented = true;     // CBuffEnd()
    static void run(PPCContext& ctx) {
        if (recordingList >= 0 && deferred) {
            finished.emplace_back(recordingList, std::move(recording));
            recording.clear();
        } else if (recordingList >= 0) {
            std::lock_guard g(gpuLock); std::lock_guard l(listLock);
            replaceList(recordingList, recording);
        }
        recordingList = -1;
        matrixMode(ctx, LOCAL_MATRIX_STACK, true);   // so later immediate draws do not pick up this list's offset
        matrixMode(ctx, 0, false);
    } };
template <> struct Slot<42> { static constexpr bool implemented = true;     // CBuffCall(id, ...)
    static void run(PPCContext& ctx) {
        std::vector<Recorded> copy;
        { std::lock_guard g(listLock); auto it = lists.find(int32_t(ctx.r4.u32)); if (it == lists.end()) return; copy = it->second; }
        if (ctx.r5.u8) {     // as the console's replay does: put the queued bone matrices in c37...
            uint32_t device = load32(ctx.r3.u32 + RENDERER_DEVICE), context = renderContext(ctx);
            uint32_t registers = std::min(load32(context + CONTEXT_BONE_COUNT) * 4, BONE_REGISTERS);
            if (registers) {
                std::memcpy(ptr(device + DEVICE_VS_CONSTANTS + BONE_REGISTER * 16), ptr(context + CONTEXT_BONES), registers * 16);
                store32(context + CONTEXT_BONE_COUNT, 0);
            }
        }
        // freed meshes stay valid until this frame is presented, so the copy is safe to draw
        for (auto& r : copy) drawConverted(ctx, 4, r.format, r.psType, &r, 0, r.mesh.count);
        ctx.r3.u64 = 1;
    } };
template <> struct Slot<43> { static constexpr bool implemented = true; static void run(PPCContext&) {} };   // CBuff tick
template <> struct Slot<44> { static constexpr bool implemented = true; static void run(PPCContext&) { deferred = true; } };   // CBuffDeferredModeStart
template <> struct Slot<45> { static constexpr bool implemented = true;     // CBuffDeferredModeEnd
    static void run(PPCContext&) {
        deferred = false;
        std::lock_guard g(gpuLock); std::lock_guard l(listLock);
        for (auto& [id, list] : finished) replaceList(id, list);
        finished.clear();
    } };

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
