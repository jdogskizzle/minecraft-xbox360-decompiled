// Vulkan backend of the PC graphics layer: one device, an offscreen frame (colour + depth) that
// render4j.cpp draws into, and frame submission. Headless for now: frames can be written out as
// PNG screenshots (MCX_SCREENSHOT=<directory>, every MCX_SCREENSHOT_EVERY frames, default 60).
#pragma once
#include <cstdint>
#include <vulkan/vulkan.h>

namespace mcx::gpu {

constexpr uint32_t FRAME_WIDTH = 1280, FRAME_HEIGHT = 720;

void init();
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

VkDevice device();
VkPhysicalDevice physicalDevice();

} // namespace mcx::gpu
