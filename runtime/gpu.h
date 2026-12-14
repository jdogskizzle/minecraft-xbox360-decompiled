// Vulkan backend of the PC graphics layer: one device, an offscreen frame (colour + depth) that
// render4j.cpp draws into, and frame submission. Headless for now: frames can be written out as
// PNG screenshots (MCX_SCREENSHOT=<directory>, every MCX_SCREENSHOT_EVERY frames, default 60).
#pragma once
#include <cstdint>
#include <vulkan/vulkan.h>

namespace mcx::gpu {

constexpr uint32_t FRAME_WIDTH = 1280, FRAME_HEIGHT = 720;

// windowed: an SDL window with a Vulkan swapchain (MCX_WINDOW=1); else headless
void init(bool windowed);
bool windowed();
// The command buffer of the frame being recorded, inside dynamic rendering to the frame target.
VkCommandBuffer frameCommands();
// Clears the frame target: colour (RGBA 0..1), depth, stencil, as selected.
void clear(bool colour, bool depth, bool stencil, const float rgba[4], float z, uint32_t s);
// Ends the frame: submits, waits, optionally writes a screenshot, and starts the next frame.
void present();
uint32_t frameCount();

// Textures: RGBA8 images with mip levels, uploaded synchronously.
struct Texture {
    VkImage image = VK_NULL_HANDLE; VkDeviceMemory memory = VK_NULL_HANDLE; VkImageView view = VK_NULL_HANDLE;
    uint32_t width = 0, height = 0, levels = 0;
};
Texture createTexture(uint32_t width, uint32_t height, uint32_t levels);
// Writes a region of one mip level from tightly packed RGBA8 pixels.
void uploadTexture(Texture& t, uint32_t level, uint32_t x, uint32_t y, uint32_t w, uint32_t h, const void* rgba);
void destroyTexture(Texture& t);

// ---- drawing ----
// Host vertex layout every game vertex format is converted to (32 bytes).
struct Vertex {
    float position[3];
    float texCoord[2];
    uint8_t colour[4];       // RGBA
    int8_t normal[4];
    int16_t lightmap[2];
};
// Uniform data: the game's vertex/pixel shader constants plus the shader selection (std140).
struct Constants {
    float vs[229][4];
    float ps[16][4];
    int32_t mode[4];         // x: vertex mode, y: pixel shader, z: alpha test on
    float alphaRef[4];
};
// Render state, in the console's Direct3D terms (blend factors, comparison functions).
struct DrawState {
    bool blend = false; uint32_t srcBlend = 1, dstBlend = 0;
    uint32_t colourMask = 0xF;
    bool depthTest = false, depthWrite = false; uint32_t depthFunc = 3;
    bool cull = false, frontClockwise = true;
    // stencil: func as the D3D comparison values; the reference replaces the value on pass
    bool stencil = false; uint32_t stencilFunc = 7, stencilRef = 0, stencilReadMask = 0xFF, stencilWriteMask = 0;
    float slopeBias = 0, depthBias = 0;      // D3DRS_SLOPESCALEDEPTHBIAS and D3DRS_DEPTHBIAS
    // texture sampling, as the console's per-texture flags: clamp u, clamp v, linear
    // minification, linear magnification (the second is for the vertex texture)
    uint8_t sampling = 0, vertexSampling = 0;
    VkPrimitiveTopology topology = VK_PRIMITIVE_TOPOLOGY_TRIANGLE_LIST;
    float viewport[4] = {0, 0, float(FRAME_WIDTH), float(FRAME_HEIGHT)};
};
void draw(const DrawState& state, const Constants& constants, const Vertex* vertices, uint32_t count,
          const Texture* diffuse, const Texture* lightmap);

// Static geometry (display lists): vertices uploaded once into a shared GPU arena. A freed
// mesh's space is reused only after the frame in flight has finished.
struct Mesh { uint64_t offset = 0; uint32_t count = 0; };
Mesh createMesh(const Vertex* vertices, uint32_t count);
void freeMesh(Mesh& mesh);
void drawMesh(const DrawState& state, const Constants& constants, const Mesh& mesh,
              const Texture* diffuse, const Texture* lightmap);

VkDevice device();
VkPhysicalDevice physicalDevice();

} // namespace mcx::gpu
