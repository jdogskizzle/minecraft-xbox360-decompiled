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

// ---- render state (slots 66-77, 95): captured for the PC renderer; the game's own code still
// runs too, so 4J's bookkeeping (saved and restored states) stays as on the console ----
gpu::DrawState drawState = [] { gpu::DrawState s; s.depthTest = true; s.depthWrite = true; s.depthFunc = 3; return s; }();
bool alphaTest = false; float alphaRef = 0.0f; uint32_t alphaFunc = 7;

#define STATE_SLOT(N, ADDRESS, BODY)                                                         \
    template <> struct Slot<N> {                                                             \
        static constexpr bool implemented = true;                                            \
        static void run(PPCContext& ctx) { BODY; PPCContext c = ctx; __imp__sub_##ADDRESS(c, g_base); } \
    };
MCX_ORIGINAL(82A19710); MCX_ORIGINAL(82A19768); MCX_ORIGINAL(82A197B0); MCX_ORIGINAL(82A19840);
MCX_ORIGINAL(82A198D8); MCX_ORIGINAL(82A19920); MCX_ORIGINAL(82A19AE8); MCX_ORIGINAL(82A19B78);
MCX_ORIGINAL(82A19BD0); MCX_ORIGINAL(82A1A9C0); MCX_ORIGINAL(82A1AD88);
STATE_SLOT(66, 82A19710, drawState.blend = ctx.r4.u8 != 0)                                  // StateSetBlendEnable
STATE_SLOT(67, 82A19768, alphaTest = ctx.r4.u8 != 0)                                        // alpha test enable
STATE_SLOT(68, 82A197B0, (drawState.srcBlend = ctx.r4.u32, drawState.dstBlend = ctx.r5.u32))   // StateSetBlendFunc
STATE_SLOT(70, 82A19840, (alphaRef = float(ctx.f1.f64), alphaFunc = ctx.r5.u32))              // StateSetAlphaFunc(ref, func)
STATE_SLOT(71, 82A198D8, drawState.depthFunc = ctx.r4.u32)                                  // StateSetDepthFunc
STATE_SLOT(72, 82A19920, drawState.depthTest = ctx.r4.u8 != 0)                              // StateSetDepthTestEnable
STATE_SLOT(75, 82A19AE8, drawState.colourMask = (ctx.r4.u8 ? 1 : 0) | (ctx.r5.u8 ? 2 : 0) | (ctx.r6.u8 ? 4 : 0) | (ctx.r7.u8 ? 8 : 0))
STATE_SLOT(76, 82A19B78, drawState.depthWrite = ctx.r4.u8 != 0)                             // StateSetDepthMask
STATE_SLOT(77, 82A19BD0, drawState.cull = ctx.r4.u8 != 0)                                   // StateSetFaceCull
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
MCX_ORIGINAL(82A1D520);                 // slot 12: MatrixGet: pixel shader index for a pixel shader type

uint32_t renderContext(PPCContext& ctx) { PPCContext c = ctx; __imp__sub_82A09F08(c, g_base); return c.r3.u32; }

float bigFloat(uint32_t a) { uint32_t u = load32(a); float f; std::memcpy(&f, &u, 4); return f; }
uint32_t floatBits(float f) { uint32_t u; std::memcpy(&u, &f, 4); return u; }

// vertex shader mode per vertex format (see shaders/mcx.vert)
int vertexMode(uint32_t format) {
    switch (format) {
    case 2: return 1; case 8: return 2; case 9: return 3;
    case 4: return 4; case 5: return 6; case 6: return 7; case 7: return 5;
    default: return 0;                // 0, 3 (texgen, approximated)
    }
}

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
        for (int i = 0; i < 4; i++) o.normal[i] = int8_t(load8(v + 24 + i));
        o.lightmap[0] = int16_t(load16(v + 28)); o.lightmap[1] = int16_t(load16(v + 30));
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

struct Recorded { uint32_t prim, format, psType; std::vector<gpu::Vertex> vertices; };
std::mutex listLock;
std::unordered_map<int32_t, std::vector<Recorded>> lists;
int32_t nextList = 1;
thread_local int32_t recordingList = -1;

void drawConverted(PPCContext& ctx, uint32_t prim, uint32_t format, uint32_t psType,
                   const std::vector<gpu::Vertex>* converted, uint32_t data, uint32_t count);

// DrawVertices(primitive, count, data, vertex format, pixel shader type)
template <> struct Slot<33> {
    static constexpr bool implemented = true;
    static void run(PPCContext& ctx) {
        uint32_t self = ctx.r3.u32, prim = ctx.r4.u32, count = ctx.r5.u32, data = ctx.r6.u32,
                 format = ctx.r7.u32, psType = ctx.r8.u32;
        static std::atomic<bool> once; logArgsOnce("DrawVertices", ctx, once);
        uint32_t device = load32(self + RENDERER_DEVICE), context = renderContext(ctx);
        if (format >= 10 || format == 1 || !count || !data) {
            static std::atomic<bool> warned;
            if (!warned.exchange(true)) log("DrawVertices: vertex format %u not supported yet", format);
            return;
        }
        if (recordingList >= 0) {                     // inside CBuffStart/CBuffEnd: record, don't draw
            Recorded r{prim, format, psType, {}};
            r.vertices.resize(count);
            for (uint32_t i = 0; i < count; i++) r.vertices[i] = convert(format, data + i * STRIDES[format]);
            std::lock_guard g(listLock);
            lists[recordingList].push_back(std::move(r));
            return;
        }
        (void)device; (void)context;
        drawConverted(ctx, prim, format, psType, nullptr, data, count);
    }
};

// draws converted or guest vertices with the current state, constants and textures
void drawConverted(PPCContext& ctx, uint32_t prim, uint32_t format, uint32_t psType,
                   const std::vector<gpu::Vertex>* converted, uint32_t data, uint32_t count) {
        uint32_t self = ctx.r3.u32, device = load32(self + RENDERER_DEVICE), context = renderContext(ctx);
        (void)context;
        // the game's own per-draw setup puts shaders, matrices and constants into the device
        { PPCContext c = ctx; c.r4.u64 = format; c.r5.u64 = psType; __imp__sub_82A1D9F8(c, g_base); }
        PPCContext c = ctx; c.r4.u64 = psType; __imp__sub_82A1ED58(c, g_base);
        uint32_t ps = c.r3.u32;

        gpu::Constants k{};
        for (int r = 0; r < 40; r++) for (int i = 0; i < 4; i++) k.vs[r][i] = bigFloat(device + DEVICE_VS_CONSTANTS + r * 16 + i * 4);
        for (int r = 0; r < 16; r++) for (int i = 0; i < 4; i++) k.ps[r][i] = bigFloat(device + DEVICE_PS_CONSTANTS + r * 16 + i * 4);
        k.mode[0] = vertexMode(format); k.mode[1] = int32_t(ps);
        k.mode[2] = alphaTest && alphaFunc != 7; k.alphaRef[0] = alphaRef;
        {
            static std::atomic<uint32_t> seen;
            if (ps < 32 && !(seen.fetch_or(1u << ps) & (1u << ps))) log("pixel shader %u first used (format %u)", ps, format);
        }

        static const int traceDraws = getenv("MCX_TRACE_DRAWS") ? atoi(getenv("MCX_TRACE_DRAWS")) : 0;
        static std::atomic<int> traced;
        if (traced < traceDraws) {
            traced++;
            gpu::Vertex v0 = convert(format, data);
            for (int m = 0; m < 2; m++) {        // MatrixGet(m): 4J's own matrix stacks
                PPCContext mc = ctx; mc.r4.u64 = m; __imp__sub_82A1D520(mc, g_base);
                uint32_t mp = mc.r3.u32;
                log("  MatrixGet(%d) = 0x%08X: [%.3f %.3f %.3f %.3f] ... [%.3f %.3f %.3f %.3f]  dirty %u", m, mp,
                    bigFloat(mp), bigFloat(mp + 4), bigFloat(mp + 8), bigFloat(mp + 12),
                    bigFloat(mp + 48), bigFloat(mp + 52), bigFloat(mp + 56), bigFloat(mp + 60), load8(context + 0x1010 + m));
            }
            auto* t = entry(bound[0]);
            log("draw prim %u count %u format %u ps %u tex %d (%ux%u) v0 (%.2f %.2f %.2f) uv (%.3f %.3f) rgba %u,%u,%u,%u "
                "matWV.r3 (%.2f %.2f %.2f) matP diag (%.4f %.4f %.4f %.4f) diffuse (%.2f %.2f %.2f %.2f) blend %d %u/%u depth %d/%d",
                prim, count, format, ps, bound[0], t ? t->texture.width : 0, t ? t->texture.height : 0,
                v0.position[0], v0.position[1], v0.position[2], v0.texCoord[0], v0.texCoord[1],
                v0.colour[0], v0.colour[1], v0.colour[2], v0.colour[3], k.vs[3][0], k.vs[3][1], k.vs[3][2],
                k.vs[4][0], k.vs[5][1], k.vs[6][2], k.vs[7][3], k.ps[0][0], k.ps[0][1], k.ps[0][2], k.ps[0][3],
                drawState.blend, drawState.srcBlend, drawState.dstBlend, drawState.depthTest, drawState.depthWrite);
        }
        std::vector<gpu::Vertex> verts;
        if (!converted) {
            verts.resize(count);
            for (uint32_t i = 0; i < count; i++) verts[i] = convert(format, data + i * STRIDES[format]);
        }
        gpu::DrawState st = drawState;
        auto list = assemble(prim, converted ? *converted : verts, st.topology);
        std::lock_guard g(gpuLock);
        auto* d = entry(bound[0]);
        auto* l = entry(bound[VERTEX_SAMPLER]);
        gpu::draw(st, k, list.data(), uint32_t(list.size()), d ? &d->texture : nullptr, l ? &l->texture : nullptr);
}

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
        std::lock_guard g(listLock);
        for (uint32_t i = 0; i < ctx.r5.u32; i++) lists.erase(int32_t(ctx.r4.u32 + i));
    } };
template <> struct Slot<38> { static constexpr bool implemented = true;     // CBuffStart(id)
    static void run(PPCContext& ctx) {
        recordingList = int32_t(ctx.r4.u32);
        std::lock_guard g(listLock);
        lists[recordingList].clear();
    } };
template <> struct Slot<39> { static constexpr bool implemented = true;     // CBuffClear(id)
    static void run(PPCContext& ctx) { std::lock_guard g(listLock); auto it = lists.find(int32_t(ctx.r4.u32)); if (it != lists.end()) it->second.clear(); } };
template <> struct Slot<40> { static constexpr bool implemented = true;     // CBuffSize(id; -1: all) -> bytes
    static void run(PPCContext& ctx) {
        std::lock_guard g(listLock);
        size_t bytes = 0;
        for (auto& [id, l] : lists)
            if (int32_t(ctx.r4.u32) == -1 || id == int32_t(ctx.r4.u32))
                for (auto& r : l) bytes += r.vertices.size() * STRIDES[r.format];
        ctx.r3.u64 = uint32_t(bytes);
    } };
template <> struct Slot<41> { static constexpr bool implemented = true;     // CBuffEnd()
    static void run(PPCContext&) { recordingList = -1; } };
template <> struct Slot<42> { static constexpr bool implemented = true;     // CBuffCall(id, ...)
    static void run(PPCContext& ctx) {
        std::vector<Recorded> copy;
        { std::lock_guard g(listLock); auto it = lists.find(int32_t(ctx.r4.u32)); if (it == lists.end()) return; copy = it->second; }
        for (auto& r : copy) drawConverted(ctx, r.prim, r.format, r.psType, &r.vertices, 0, uint32_t(r.vertices.size()));
        ctx.r3.u64 = 1;
    } };
template <> struct Slot<43> { static constexpr bool implemented = true; static void run(PPCContext&) {} };   // CBuff tick
template <> struct Slot<44> { static constexpr bool implemented = true; static void run(PPCContext&) {} };   // deferred mode start
template <> struct Slot<45> { static constexpr bool implemented = true; static void run(PPCContext&) {} };   // deferred mode end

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
