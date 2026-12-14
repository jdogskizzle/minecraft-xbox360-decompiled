#include "gpu.h"
#include "guest.h"
#include <cstdlib>
#include <algorithm>
#include <chrono>
#include <thread>
#include <cstring>
#include <string>
#include <vector>

#include <map>
#include <SDL3/SDL.h>
#include <SDL3/SDL_vulkan.h>
#include <mcx_vert.h>
#include <mcx_frag.h>

#define STB_IMAGE_WRITE_IMPLEMENTATION
#include <stb_image_write.h>

namespace mcx::gpu {

namespace {

VkInstance instance;
VkPhysicalDevice physical;
VkDevice dev;
VkQueue queue;
uint32_t queueFamily;
VkCommandPool pool;
VkCommandBuffer cmd;
VkFence fence;

struct Image { VkImage image; VkDeviceMemory memory; VkImageView view; };
Image colour, depth;
VkFormat depthFormat;
VkBuffer readback; VkDeviceMemory readbackMemory; void* readbackMap;
uint32_t frames;
bool recording;

// window
SDL_Window* window;
VkSurfaceKHR surface;
VkSwapchainKHR swapchain;
VkExtent2D swapExtent;
std::vector<VkImage> swapImages;
VkSemaphore acquired, rendered;
bool swapchainStale;

// drawing
VkDescriptorSetLayout setLayout;
VkPipelineLayout pipelineLayout;
VkShaderModule vertModule, fragModule;
VkSampler samplers[16];              // indexed by the sampling flags of DrawState
Texture white;
struct Ring { VkBuffer buffer; VkDeviceMemory memory; uint8_t* map; VkDeviceSize size, used; };
Ring vertexRing, uniformRing;
VkDeviceSize uniformAlign;
std::map<uint64_t, VkPipeline> pipelines;
PFN_vkCmdPushDescriptorSetKHR pushDescriptorSet;

// static mesh arena: first fit over free blocks (offset -> size); frees wait for the frame
Ring meshArena;
std::map<uint64_t, uint64_t> meshFree;
std::vector<std::pair<uint64_t, uint64_t>> meshRetired;

void releaseRetired() {
    for (auto [offset, size] : meshRetired) {
        auto next = meshFree.lower_bound(offset);
        if (next != meshFree.end() && offset + size == next->first) { size += next->second; next = meshFree.erase(next); }
        if (next != meshFree.begin()) {
            auto prev = std::prev(next);
            if (prev->first + prev->second == offset) { prev->second += size; continue; }
        }
        meshFree[offset] = size;
    }
    meshRetired.clear();
}
uint64_t meshBytes(uint32_t count) { return (uint64_t(count) * sizeof(Vertex) + 255) & ~255ull; }

void check(VkResult r, const char* what) { if (r != VK_SUCCESS) fatal("Vulkan: %s failed (%d)", what, int(r)); }

uint32_t memoryType(uint32_t bits, VkMemoryPropertyFlags want) {
    VkPhysicalDeviceMemoryProperties p;
    vkGetPhysicalDeviceMemoryProperties(physical, &p);
    for (uint32_t i = 0; i < p.memoryTypeCount; i++)
        if ((bits & (1u << i)) && (p.memoryTypes[i].propertyFlags & want) == want) return i;
    fatal("Vulkan: no suitable memory type");
}

Image makeImage(VkFormat format, VkImageUsageFlags usage, VkImageAspectFlags aspect) {
    Image img{};
    VkImageCreateInfo ci{VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO};
    ci.imageType = VK_IMAGE_TYPE_2D; ci.format = format; ci.extent = {FRAME_WIDTH, FRAME_HEIGHT, 1};
    ci.mipLevels = 1; ci.arrayLayers = 1; ci.samples = VK_SAMPLE_COUNT_1_BIT; ci.tiling = VK_IMAGE_TILING_OPTIMAL;
    ci.usage = usage; ci.initialLayout = VK_IMAGE_LAYOUT_UNDEFINED;
    check(vkCreateImage(dev, &ci, nullptr, &img.image), "vkCreateImage");
    VkMemoryRequirements req; vkGetImageMemoryRequirements(dev, img.image, &req);
    VkMemoryAllocateInfo ai{VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO};
    ai.allocationSize = req.size; ai.memoryTypeIndex = memoryType(req.memoryTypeBits, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT);
    check(vkAllocateMemory(dev, &ai, nullptr, &img.memory), "vkAllocateMemory");
    vkBindImageMemory(dev, img.image, img.memory, 0);
    VkImageViewCreateInfo vi{VK_STRUCTURE_TYPE_IMAGE_VIEW_CREATE_INFO};
    vi.image = img.image; vi.viewType = VK_IMAGE_VIEW_TYPE_2D; vi.format = format;
    vi.subresourceRange = {aspect, 0, 1, 0, 1};
    check(vkCreateImageView(dev, &vi, nullptr, &img.view), "vkCreateImageView");
    return img;
}

void barrier(VkImage image, VkImageAspectFlags aspect, VkImageLayout from, VkImageLayout to,
             VkPipelineStageFlags2 srcStage, VkAccessFlags2 srcAccess, VkPipelineStageFlags2 dstStage, VkAccessFlags2 dstAccess) {
    VkImageMemoryBarrier2 b{VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER_2};
    b.srcStageMask = srcStage; b.srcAccessMask = srcAccess; b.dstStageMask = dstStage; b.dstAccessMask = dstAccess;
    b.oldLayout = from; b.newLayout = to; b.image = image; b.subresourceRange = {aspect, 0, 1, 0, 1};
    VkDependencyInfo d{VK_STRUCTURE_TYPE_DEPENDENCY_INFO};
    d.imageMemoryBarrierCount = 1; d.pImageMemoryBarriers = &b;
    vkCmdPipelineBarrier2(cmd, &d);
}

Ring makeRing(VkDeviceSize size, VkBufferUsageFlags usage) {
    Ring r{}; r.size = size;
    VkBufferCreateInfo bci{VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO};
    bci.size = size; bci.usage = usage;
    check(vkCreateBuffer(dev, &bci, nullptr, &r.buffer), "vkCreateBuffer(ring)");
    VkMemoryRequirements req; vkGetBufferMemoryRequirements(dev, r.buffer, &req);
    VkMemoryAllocateInfo ai{VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO};
    ai.allocationSize = req.size;
    ai.memoryTypeIndex = memoryType(req.memoryTypeBits, VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT);
    check(vkAllocateMemory(dev, &ai, nullptr, &r.memory), "vkAllocateMemory(ring)");
    vkBindBufferMemory(dev, r.buffer, r.memory, 0);
    void* m; vkMapMemory(dev, r.memory, 0, VK_WHOLE_SIZE, 0, &m); r.map = static_cast<uint8_t*>(m);
    return r;
}

// Space in a per-frame ring; the frame is synchronous, so rings reset every frame.
VkDeviceSize ringAlloc(Ring& r, VkDeviceSize size, VkDeviceSize align) {
    VkDeviceSize at = (r.used + align - 1) & ~(align - 1);
    if (at + size > r.size) fatal("per-frame GPU ring full (%llu bytes)", (unsigned long long)r.size);
    r.used = at + size;
    return at;
}

VkShaderModule makeShader(const uint32_t* code, size_t bytes) {
    VkShaderModuleCreateInfo ci{VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO};
    ci.codeSize = bytes; ci.pCode = code;
    VkShaderModule m; check(vkCreateShaderModule(dev, &ci, nullptr, &m), "vkCreateShaderModule");
    return m;
}

VkSampler makeSampler(uint32_t flags) {
    VkSamplerCreateInfo ci{VK_STRUCTURE_TYPE_SAMPLER_CREATE_INFO};
    ci.minFilter = flags & 4 ? VK_FILTER_LINEAR : VK_FILTER_NEAREST;
    ci.magFilter = flags & 8 ? VK_FILTER_LINEAR : VK_FILTER_NEAREST;
    ci.mipmapMode = VK_SAMPLER_MIPMAP_MODE_NEAREST;
    // only level 0 for now: levels the game does not upload would sample as black
    ci.addressModeU = flags & 1 ? VK_SAMPLER_ADDRESS_MODE_CLAMP_TO_EDGE : VK_SAMPLER_ADDRESS_MODE_REPEAT;
    ci.addressModeV = flags & 2 ? VK_SAMPLER_ADDRESS_MODE_CLAMP_TO_EDGE : VK_SAMPLER_ADDRESS_MODE_REPEAT;
    ci.addressModeW = VK_SAMPLER_ADDRESS_MODE_CLAMP_TO_EDGE; ci.maxLod = 0.0f;
    VkSampler s; check(vkCreateSampler(dev, &ci, nullptr, &s), "vkCreateSampler");
    return s;
}

// Xenos blend factors -> Vulkan
VkBlendFactor blendFactor(uint32_t f) {
    switch (f) {
    case 0: return VK_BLEND_FACTOR_ZERO;                  case 1: return VK_BLEND_FACTOR_ONE;
    case 4: return VK_BLEND_FACTOR_SRC_COLOR;             case 5: return VK_BLEND_FACTOR_ONE_MINUS_SRC_COLOR;
    case 6: return VK_BLEND_FACTOR_SRC_ALPHA;             case 7: return VK_BLEND_FACTOR_ONE_MINUS_SRC_ALPHA;
    case 8: return VK_BLEND_FACTOR_DST_COLOR;             case 9: return VK_BLEND_FACTOR_ONE_MINUS_DST_COLOR;
    case 10: return VK_BLEND_FACTOR_DST_ALPHA;            case 11: return VK_BLEND_FACTOR_ONE_MINUS_DST_ALPHA;
    case 12: return VK_BLEND_FACTOR_CONSTANT_COLOR;       case 13: return VK_BLEND_FACTOR_ONE_MINUS_CONSTANT_COLOR;
    case 14: return VK_BLEND_FACTOR_CONSTANT_ALPHA;       case 15: return VK_BLEND_FACTOR_ONE_MINUS_CONSTANT_ALPHA;
    case 16: return VK_BLEND_FACTOR_SRC_ALPHA_SATURATE;
    default: return VK_BLEND_FACTOR_ONE;
    }
}

VkPipeline pipelineFor(const DrawState& st) {
    bool lines = st.topology == VK_PRIMITIVE_TOPOLOGY_LINE_LIST || st.topology == VK_PRIMITIVE_TOPOLOGY_LINE_STRIP;
    bool points = st.topology == VK_PRIMITIVE_TOPOLOGY_POINT_LIST;
    uint64_t key = uint64_t(st.blend) | uint64_t(st.srcBlend & 31) << 1 | uint64_t(st.dstBlend & 31) << 6 |
                   uint64_t(st.colourMask & 15) << 11 | uint64_t(lines) << 15 | uint64_t(points) << 16;
    auto it = pipelines.find(key);
    if (it != pipelines.end()) return it->second;

    VkPipelineShaderStageCreateInfo stages[2]{};
    stages[0] = {VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, nullptr, 0, VK_SHADER_STAGE_VERTEX_BIT, vertModule, "main", nullptr};
    stages[1] = {VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, nullptr, 0, VK_SHADER_STAGE_FRAGMENT_BIT, fragModule, "main", nullptr};
    VkVertexInputBindingDescription binding{0, sizeof(Vertex), VK_VERTEX_INPUT_RATE_VERTEX};
    VkVertexInputAttributeDescription attrs[5] = {
        {0, 0, VK_FORMAT_R32G32B32_SFLOAT, offsetof(Vertex, position)},
        {1, 0, VK_FORMAT_R32G32_SFLOAT, offsetof(Vertex, texCoord)},
        {2, 0, VK_FORMAT_R8G8B8A8_UNORM, offsetof(Vertex, colour)},
        {3, 0, VK_FORMAT_R8G8B8A8_SNORM, offsetof(Vertex, normal)},
        {4, 0, VK_FORMAT_R16G16_SSCALED, offsetof(Vertex, lightmap)},
    };
    VkPipelineVertexInputStateCreateInfo vi{VK_STRUCTURE_TYPE_PIPELINE_VERTEX_INPUT_STATE_CREATE_INFO};
    vi.vertexBindingDescriptionCount = 1; vi.pVertexBindingDescriptions = &binding;
    vi.vertexAttributeDescriptionCount = 5; vi.pVertexAttributeDescriptions = attrs;
    VkPipelineInputAssemblyStateCreateInfo ia{VK_STRUCTURE_TYPE_PIPELINE_INPUT_ASSEMBLY_STATE_CREATE_INFO};
    ia.topology = points ? VK_PRIMITIVE_TOPOLOGY_POINT_LIST : lines ? VK_PRIMITIVE_TOPOLOGY_LINE_LIST : VK_PRIMITIVE_TOPOLOGY_TRIANGLE_LIST;
    VkPipelineViewportStateCreateInfo vp{VK_STRUCTURE_TYPE_PIPELINE_VIEWPORT_STATE_CREATE_INFO};
    vp.viewportCount = 1; vp.scissorCount = 1;
    VkPipelineRasterizationStateCreateInfo rs{VK_STRUCTURE_TYPE_PIPELINE_RASTERIZATION_STATE_CREATE_INFO};
    rs.polygonMode = VK_POLYGON_MODE_FILL; rs.lineWidth = 1.0f; rs.depthBiasEnable = VK_TRUE;
    VkPipelineMultisampleStateCreateInfo ms{VK_STRUCTURE_TYPE_PIPELINE_MULTISAMPLE_STATE_CREATE_INFO};
    ms.rasterizationSamples = VK_SAMPLE_COUNT_1_BIT;
    VkPipelineDepthStencilStateCreateInfo ds{VK_STRUCTURE_TYPE_PIPELINE_DEPTH_STENCIL_STATE_CREATE_INFO};
    VkPipelineColorBlendAttachmentState ba{};
    ba.blendEnable = st.blend;
    ba.srcColorBlendFactor = ba.srcAlphaBlendFactor = blendFactor(st.srcBlend);
    ba.dstColorBlendFactor = ba.dstAlphaBlendFactor = blendFactor(st.dstBlend);
    ba.colorBlendOp = ba.alphaBlendOp = VK_BLEND_OP_ADD;
    ba.colorWriteMask = st.colourMask;
    VkPipelineColorBlendStateCreateInfo cb{VK_STRUCTURE_TYPE_PIPELINE_COLOR_BLEND_STATE_CREATE_INFO};
    cb.attachmentCount = 1; cb.pAttachments = &ba;
    VkDynamicState dyn[] = {VK_DYNAMIC_STATE_VIEWPORT, VK_DYNAMIC_STATE_SCISSOR, VK_DYNAMIC_STATE_CULL_MODE,
                            VK_DYNAMIC_STATE_FRONT_FACE, VK_DYNAMIC_STATE_DEPTH_TEST_ENABLE, VK_DYNAMIC_STATE_DEPTH_WRITE_ENABLE,
                            VK_DYNAMIC_STATE_DEPTH_COMPARE_OP, VK_DYNAMIC_STATE_PRIMITIVE_TOPOLOGY, VK_DYNAMIC_STATE_BLEND_CONSTANTS,
                            VK_DYNAMIC_STATE_STENCIL_TEST_ENABLE, VK_DYNAMIC_STATE_STENCIL_OP, VK_DYNAMIC_STATE_STENCIL_COMPARE_MASK,
                            VK_DYNAMIC_STATE_STENCIL_WRITE_MASK, VK_DYNAMIC_STATE_STENCIL_REFERENCE, VK_DYNAMIC_STATE_DEPTH_BIAS};
    VkPipelineDynamicStateCreateInfo dy{VK_STRUCTURE_TYPE_PIPELINE_DYNAMIC_STATE_CREATE_INFO};
    dy.dynamicStateCount = sizeof dyn / sizeof *dyn; dy.pDynamicStates = dyn;
    VkFormat colourFormat = VK_FORMAT_R8G8B8A8_UNORM;
    VkPipelineRenderingCreateInfo rci{VK_STRUCTURE_TYPE_PIPELINE_RENDERING_CREATE_INFO};
    rci.colorAttachmentCount = 1; rci.pColorAttachmentFormats = &colourFormat;
    rci.depthAttachmentFormat = depthFormat; rci.stencilAttachmentFormat = depthFormat;
    VkGraphicsPipelineCreateInfo pci{VK_STRUCTURE_TYPE_GRAPHICS_PIPELINE_CREATE_INFO};
    pci.pNext = &rci; pci.stageCount = 2; pci.pStages = stages; pci.pVertexInputState = &vi; pci.pInputAssemblyState = &ia;
    pci.pViewportState = &vp; pci.pRasterizationState = &rs; pci.pMultisampleState = &ms; pci.pDepthStencilState = &ds;
    pci.pColorBlendState = &cb; pci.pDynamicState = &dy; pci.layout = pipelineLayout;
    VkPipeline p; check(vkCreateGraphicsPipelines(dev, VK_NULL_HANDLE, 1, &pci, nullptr, &p), "vkCreateGraphicsPipelines");
    pipelines[key] = p;
    return p;
}

void initDrawing() {
    VkDescriptorSetLayoutBinding b[3] = {
        {0, VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER, 1, VK_SHADER_STAGE_VERTEX_BIT | VK_SHADER_STAGE_FRAGMENT_BIT, nullptr},
        {1, VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, 1, VK_SHADER_STAGE_FRAGMENT_BIT, nullptr},
        {2, VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, 1, VK_SHADER_STAGE_VERTEX_BIT, nullptr},
    };
    VkDescriptorSetLayoutCreateInfo lci{VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO};
    lci.flags = VK_DESCRIPTOR_SET_LAYOUT_CREATE_PUSH_DESCRIPTOR_BIT_KHR; lci.bindingCount = 3; lci.pBindings = b;
    check(vkCreateDescriptorSetLayout(dev, &lci, nullptr, &setLayout), "vkCreateDescriptorSetLayout");
    VkPipelineLayoutCreateInfo plci{VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO};
    plci.setLayoutCount = 1; plci.pSetLayouts = &setLayout;
    check(vkCreatePipelineLayout(dev, &plci, nullptr, &pipelineLayout), "vkCreatePipelineLayout");
    vertModule = makeShader(mcx_vert, sizeof mcx_vert);
    fragModule = makeShader(mcx_frag, sizeof mcx_frag);
    for (uint32_t i = 0; i < 16; i++) samplers[i] = makeSampler(i);
    pushDescriptorSet = reinterpret_cast<PFN_vkCmdPushDescriptorSetKHR>(vkGetDeviceProcAddr(dev, "vkCmdPushDescriptorSetKHR"));
    VkPhysicalDeviceProperties props; vkGetPhysicalDeviceProperties(physical, &props);
    uniformAlign = std::max<VkDeviceSize>(props.limits.minUniformBufferOffsetAlignment, 16);
    vertexRing = makeRing(64u << 20, VK_BUFFER_USAGE_VERTEX_BUFFER_BIT);
    uniformRing = makeRing(128u << 20, VK_BUFFER_USAGE_UNIFORM_BUFFER_BIT);
    meshArena = makeRing(768u << 20, VK_BUFFER_USAGE_VERTEX_BUFFER_BIT);
    meshFree[0] = meshArena.size;
    white = createTexture(1, 1, 1);
    const uint8_t px[4] = {255, 255, 255, 255};
    uploadTexture(white, 0, 0, 0, 1, 1, px);
}

void createSwapchain() {
    vkDeviceWaitIdle(dev);
    VkSurfaceCapabilitiesKHR caps;
    vkGetPhysicalDeviceSurfaceCapabilitiesKHR(physical, surface, &caps);
    swapExtent = caps.currentExtent.width != UINT32_MAX ? caps.currentExtent : VkExtent2D{FRAME_WIDTH, FRAME_HEIGHT};
    if (!swapExtent.width || !swapExtent.height) { swapchainStale = true; return; }   // minimised
    uint32_t n = 0;
    vkGetPhysicalDeviceSurfaceFormatsKHR(physical, surface, &n, nullptr);
    std::vector<VkSurfaceFormatKHR> formats(n);
    vkGetPhysicalDeviceSurfaceFormatsKHR(physical, surface, &n, formats.data());
    VkSurfaceFormatKHR format = formats[0];
    for (auto& f : formats) if (f.format == VK_FORMAT_B8G8R8A8_UNORM || f.format == VK_FORMAT_R8G8B8A8_UNORM) { format = f; break; }
    VkSwapchainCreateInfoKHR ci{VK_STRUCTURE_TYPE_SWAPCHAIN_CREATE_INFO_KHR};
    ci.surface = surface; ci.minImageCount = std::max(caps.minImageCount, 2u);
    if (caps.maxImageCount) ci.minImageCount = std::min(ci.minImageCount, caps.maxImageCount);
    ci.imageFormat = format.format; ci.imageColorSpace = format.colorSpace; ci.imageExtent = swapExtent;
    ci.imageArrayLayers = 1; ci.imageUsage = VK_IMAGE_USAGE_TRANSFER_DST_BIT;
    ci.preTransform = caps.currentTransform; ci.compositeAlpha = VK_COMPOSITE_ALPHA_OPAQUE_BIT_KHR;
    ci.presentMode = VK_PRESENT_MODE_FIFO_KHR; ci.clipped = VK_TRUE; ci.oldSwapchain = swapchain;
    VkSwapchainKHR next;
    check(vkCreateSwapchainKHR(dev, &ci, nullptr, &next), "vkCreateSwapchainKHR");
    if (swapchain) vkDestroySwapchainKHR(dev, swapchain, nullptr);
    swapchain = next;
    vkGetSwapchainImagesKHR(dev, swapchain, &n, nullptr);
    swapImages.resize(n);
    vkGetSwapchainImagesKHR(dev, swapchain, &n, swapImages.data());
    swapchainStale = false;
}

void beginFrame() {
    vertexRing.used = uniformRing.used = 0;
    check(vkResetCommandBuffer(cmd, 0), "vkResetCommandBuffer");
    VkCommandBufferBeginInfo bi{VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
    bi.flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT;
    check(vkBeginCommandBuffer(cmd, &bi), "vkBeginCommandBuffer");
    // the frame target keeps its contents between frames, as the console's front buffer copy does
    barrier(colour.image, VK_IMAGE_ASPECT_COLOR_BIT, frames ? VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL : VK_IMAGE_LAYOUT_UNDEFINED,
            VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL, VK_PIPELINE_STAGE_2_TRANSFER_BIT, 0,
            VK_PIPELINE_STAGE_2_COLOR_ATTACHMENT_OUTPUT_BIT, VK_ACCESS_2_COLOR_ATTACHMENT_WRITE_BIT | VK_ACCESS_2_COLOR_ATTACHMENT_READ_BIT);
    barrier(depth.image, VK_IMAGE_ASPECT_DEPTH_BIT | VK_IMAGE_ASPECT_STENCIL_BIT,
            frames ? VK_IMAGE_LAYOUT_DEPTH_STENCIL_ATTACHMENT_OPTIMAL : VK_IMAGE_LAYOUT_UNDEFINED,
            VK_IMAGE_LAYOUT_DEPTH_STENCIL_ATTACHMENT_OPTIMAL, VK_PIPELINE_STAGE_2_LATE_FRAGMENT_TESTS_BIT, VK_ACCESS_2_DEPTH_STENCIL_ATTACHMENT_WRITE_BIT,
            VK_PIPELINE_STAGE_2_EARLY_FRAGMENT_TESTS_BIT, VK_ACCESS_2_DEPTH_STENCIL_ATTACHMENT_READ_BIT | VK_ACCESS_2_DEPTH_STENCIL_ATTACHMENT_WRITE_BIT);
    VkRenderingAttachmentInfo ca{VK_STRUCTURE_TYPE_RENDERING_ATTACHMENT_INFO};
    ca.imageView = colour.view; ca.imageLayout = VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL;
    ca.loadOp = VK_ATTACHMENT_LOAD_OP_LOAD; ca.storeOp = VK_ATTACHMENT_STORE_OP_STORE;
    VkRenderingAttachmentInfo da = ca;
    da.imageView = depth.view; da.imageLayout = VK_IMAGE_LAYOUT_DEPTH_STENCIL_ATTACHMENT_OPTIMAL;
    VkRenderingInfo ri{VK_STRUCTURE_TYPE_RENDERING_INFO};
    ri.renderArea = {{0, 0}, {FRAME_WIDTH, FRAME_HEIGHT}}; ri.layerCount = 1;
    ri.colorAttachmentCount = 1; ri.pColorAttachments = &ca; ri.pDepthAttachment = &da; ri.pStencilAttachment = &da;
    vkCmdBeginRendering(cmd, &ri);
    recording = true;
}

void writeScreenshot() {
    static const char* dir = getenv("MCX_SCREENSHOT");
    static const int every = getenv("MCX_SCREENSHOT_EVERY") ? atoi(getenv("MCX_SCREENSHOT_EVERY")) : 60;
    if (!dir || every <= 0) return;
    std::string path = std::string(dir) + "/frame" + std::to_string(frames) + ".png";
    std::vector<uint8_t> rgb(FRAME_WIDTH * FRAME_HEIGHT * 3);
    const uint8_t* src = static_cast<const uint8_t*>(readbackMap);
    for (uint32_t i = 0; i < FRAME_WIDTH * FRAME_HEIGHT; i++) std::memcpy(&rgb[i * 3], src + i * 4, 3);
    if (stbi_write_png(path.c_str(), FRAME_WIDTH, FRAME_HEIGHT, 3, rgb.data(), FRAME_WIDTH * 3)) log("screenshot %s", path.c_str());
}

} // namespace

namespace { bool wantWindow; void createSwapchain(); }

bool windowed() { return window != nullptr; }

void init(bool windowedMode) {
    wantWindow = windowedMode;
    VkApplicationInfo app{VK_STRUCTURE_TYPE_APPLICATION_INFO};
    app.pApplicationName = "mcx"; app.apiVersion = VK_API_VERSION_1_3;
    VkInstanceCreateInfo ici{VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO};
    ici.pApplicationInfo = &app;
    if (wantWindow) {
        if (!SDL_Init(SDL_INIT_VIDEO | SDL_INIT_GAMEPAD | SDL_INIT_EVENTS)) fatal("SDL_Init: %s", SDL_GetError());
        window = SDL_CreateWindow("Minecraft: Xbox 360 Edition", FRAME_WIDTH, FRAME_HEIGHT,
                                  SDL_WINDOW_VULKAN | SDL_WINDOW_RESIZABLE | SDL_WINDOW_FULLSCREEN);
        if (!window) fatal("SDL_CreateWindow: %s", SDL_GetError());
        Uint32 n = 0;
        const char* const* ext = SDL_Vulkan_GetInstanceExtensions(&n);
        ici.enabledExtensionCount = n; ici.ppEnabledExtensionNames = ext;
    }
    check(vkCreateInstance(&ici, nullptr, &instance), "vkCreateInstance");
    uint32_t n = 0;
    vkEnumeratePhysicalDevices(instance, &n, nullptr);
    if (!n) fatal("Vulkan: no devices");
    std::vector<VkPhysicalDevice> devices(n);
    vkEnumeratePhysicalDevices(instance, &n, devices.data());
    physical = devices[0];
    for (auto d : devices) {                       // prefer a discrete GPU
        VkPhysicalDeviceProperties p; vkGetPhysicalDeviceProperties(d, &p);
        if (p.deviceType == VK_PHYSICAL_DEVICE_TYPE_DISCRETE_GPU) { physical = d; break; }
    }
    VkPhysicalDeviceProperties props; vkGetPhysicalDeviceProperties(physical, &props);
    vkGetPhysicalDeviceQueueFamilyProperties(physical, &n, nullptr);
    std::vector<VkQueueFamilyProperties> families(n);
    vkGetPhysicalDeviceQueueFamilyProperties(physical, &n, families.data());
    queueFamily = UINT32_MAX;
    for (uint32_t i = 0; i < n; i++) if (families[i].queueFlags & VK_QUEUE_GRAPHICS_BIT) { queueFamily = i; break; }
    if (queueFamily == UINT32_MAX) fatal("Vulkan: no graphics queue");
    if (window) {
        if (!SDL_Vulkan_CreateSurface(window, instance, nullptr, &surface)) fatal("SDL_Vulkan_CreateSurface: %s", SDL_GetError());
        VkBool32 ok = VK_FALSE;
        vkGetPhysicalDeviceSurfaceSupportKHR(physical, queueFamily, surface, &ok);
        if (!ok) fatal("Vulkan: the graphics queue cannot present to the window");
    }

    float priority = 1.0f;
    VkDeviceQueueCreateInfo qci{VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO};
    qci.queueFamilyIndex = queueFamily; qci.queueCount = 1; qci.pQueuePriorities = &priority;
    VkPhysicalDeviceVulkan13Features f13{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_3_FEATURES};
    f13.dynamicRendering = VK_TRUE; f13.synchronization2 = VK_TRUE;
    const char* extensions[] = {VK_KHR_PUSH_DESCRIPTOR_EXTENSION_NAME, VK_KHR_SWAPCHAIN_EXTENSION_NAME};
    VkDeviceCreateInfo dci{VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO};
    dci.pNext = &f13; dci.queueCreateInfoCount = 1; dci.pQueueCreateInfos = &qci;
    dci.enabledExtensionCount = window ? 2 : 1; dci.ppEnabledExtensionNames = extensions;
    check(vkCreateDevice(physical, &dci, nullptr, &dev), "vkCreateDevice");
    vkGetDeviceQueue(dev, queueFamily, 0, &queue);
    log("Vulkan: %s (API %u.%u)", props.deviceName, VK_API_VERSION_MAJOR(props.apiVersion), VK_API_VERSION_MINOR(props.apiVersion));

    VkCommandPoolCreateInfo pci{VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO};
    pci.flags = VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT; pci.queueFamilyIndex = queueFamily;
    check(vkCreateCommandPool(dev, &pci, nullptr, &pool), "vkCreateCommandPool");
    VkCommandBufferAllocateInfo cai{VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO};
    cai.commandPool = pool; cai.level = VK_COMMAND_BUFFER_LEVEL_PRIMARY; cai.commandBufferCount = 1;
    check(vkAllocateCommandBuffers(dev, &cai, &cmd), "vkAllocateCommandBuffers");
    VkFenceCreateInfo fci{VK_STRUCTURE_TYPE_FENCE_CREATE_INFO};
    check(vkCreateFence(dev, &fci, nullptr, &fence), "vkCreateFence");

    colour = makeImage(VK_FORMAT_R8G8B8A8_UNORM, VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT, VK_IMAGE_ASPECT_COLOR_BIT);
    depthFormat = VK_FORMAT_D24_UNORM_S8_UINT;
    VkFormatProperties fp; vkGetPhysicalDeviceFormatProperties(physical, depthFormat, &fp);
    if (!(fp.optimalTilingFeatures & VK_FORMAT_FEATURE_DEPTH_STENCIL_ATTACHMENT_BIT)) depthFormat = VK_FORMAT_D32_SFLOAT_S8_UINT;
    depth = makeImage(depthFormat, VK_IMAGE_USAGE_DEPTH_STENCIL_ATTACHMENT_BIT, VK_IMAGE_ASPECT_DEPTH_BIT | VK_IMAGE_ASPECT_STENCIL_BIT);

    VkBufferCreateInfo bci{VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO};
    bci.size = FRAME_WIDTH * FRAME_HEIGHT * 4; bci.usage = VK_BUFFER_USAGE_TRANSFER_DST_BIT;
    check(vkCreateBuffer(dev, &bci, nullptr, &readback), "vkCreateBuffer");
    VkMemoryRequirements req; vkGetBufferMemoryRequirements(dev, readback, &req);
    VkMemoryAllocateInfo ai{VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO};
    ai.allocationSize = req.size;
    ai.memoryTypeIndex = memoryType(req.memoryTypeBits, VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT);
    check(vkAllocateMemory(dev, &ai, nullptr, &readbackMemory), "vkAllocateMemory");
    vkBindBufferMemory(dev, readback, readbackMemory, 0);
    vkMapMemory(dev, readbackMemory, 0, VK_WHOLE_SIZE, 0, &readbackMap);

    initDrawing();
    if (window) {
        VkSemaphoreCreateInfo sci{VK_STRUCTURE_TYPE_SEMAPHORE_CREATE_INFO};
        vkCreateSemaphore(dev, &sci, nullptr, &acquired); vkCreateSemaphore(dev, &sci, nullptr, &rendered);
        createSwapchain();
    }
    beginFrame();
}

VkCommandBuffer frameCommands() { return cmd; }
VkDevice device() { return dev; }
VkPhysicalDevice physicalDevice() { return physical; }
uint32_t frameCount() { return frames; }

void clear(bool c, bool d, bool s, const float rgba[4], float z, uint32_t stencil) {
    VkClearAttachment att[2]; uint32_t n = 0;
    if (c) { att[n] = {VK_IMAGE_ASPECT_COLOR_BIT, 0, {}}; std::memcpy(att[n].clearValue.color.float32, rgba, 16); n++; }
    if (d || s) {
        att[n] = {VkImageAspectFlags((d ? VK_IMAGE_ASPECT_DEPTH_BIT : 0) | (s ? VK_IMAGE_ASPECT_STENCIL_BIT : 0)), 0, {}};
        att[n].clearValue.depthStencil = {z, stencil}; n++;
    }
    VkClearRect rect{{{0, 0}, {FRAME_WIDTH, FRAME_HEIGHT}}, 0, 1};
    if (n) vkCmdClearAttachments(cmd, n, att, 1, &rect);
}

Texture createTexture(uint32_t width, uint32_t height, uint32_t levels) {
    Texture t; t.width = width; t.height = height; t.levels = levels ? levels : 1;
    VkImageCreateInfo ci{VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO};
    ci.imageType = VK_IMAGE_TYPE_2D; ci.format = VK_FORMAT_R8G8B8A8_UNORM; ci.extent = {width, height, 1};
    ci.mipLevels = t.levels; ci.arrayLayers = 1; ci.samples = VK_SAMPLE_COUNT_1_BIT; ci.tiling = VK_IMAGE_TILING_OPTIMAL;
    ci.usage = VK_IMAGE_USAGE_SAMPLED_BIT | VK_IMAGE_USAGE_TRANSFER_DST_BIT; ci.initialLayout = VK_IMAGE_LAYOUT_UNDEFINED;
    check(vkCreateImage(dev, &ci, nullptr, &t.image), "vkCreateImage(texture)");
    VkMemoryRequirements req; vkGetImageMemoryRequirements(dev, t.image, &req);
    VkMemoryAllocateInfo ai{VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO};
    ai.allocationSize = req.size; ai.memoryTypeIndex = memoryType(req.memoryTypeBits, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT);
    check(vkAllocateMemory(dev, &ai, nullptr, &t.memory), "vkAllocateMemory(texture)");
    vkBindImageMemory(dev, t.image, t.memory, 0);
    VkImageViewCreateInfo vi{VK_STRUCTURE_TYPE_IMAGE_VIEW_CREATE_INFO};
    vi.image = t.image; vi.viewType = VK_IMAGE_VIEW_TYPE_2D; vi.format = VK_FORMAT_R8G8B8A8_UNORM;
    vi.subresourceRange = {VK_IMAGE_ASPECT_COLOR_BIT, 0, t.levels, 0, 1};
    check(vkCreateImageView(dev, &vi, nullptr, &t.view), "vkCreateImageView(texture)");
    // start every level in the shader-read layout, zeroed, so unwritten levels sample as black
    std::vector<uint8_t> zero(size_t(width) * height * 4);
    for (uint32_t l = 0; l < t.levels; l++)
        uploadTexture(t, l, 0, 0, std::max(1u, width >> l), std::max(1u, height >> l), zero.data());
    return t;
}

void uploadTexture(Texture& t, uint32_t level, uint32_t x, uint32_t y, uint32_t w, uint32_t h, const void* rgba) {
    VkDeviceSize size = VkDeviceSize(w) * h * 4;
    VkBuffer staging; VkDeviceMemory stagingMemory;
    VkBufferCreateInfo bci{VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO};
    bci.size = size; bci.usage = VK_BUFFER_USAGE_TRANSFER_SRC_BIT;
    check(vkCreateBuffer(dev, &bci, nullptr, &staging), "vkCreateBuffer(staging)");
    VkMemoryRequirements req; vkGetBufferMemoryRequirements(dev, staging, &req);
    VkMemoryAllocateInfo ai{VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO};
    ai.allocationSize = req.size;
    ai.memoryTypeIndex = memoryType(req.memoryTypeBits, VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT);
    check(vkAllocateMemory(dev, &ai, nullptr, &stagingMemory), "vkAllocateMemory(staging)");
    vkBindBufferMemory(dev, staging, stagingMemory, 0);
    void* map; vkMapMemory(dev, stagingMemory, 0, size, 0, &map);
    std::memcpy(map, rgba, size);
    vkUnmapMemory(dev, stagingMemory);

    VkCommandBuffer c;
    VkCommandBufferAllocateInfo cai{VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO};
    cai.commandPool = pool; cai.level = VK_COMMAND_BUFFER_LEVEL_PRIMARY; cai.commandBufferCount = 1;
    check(vkAllocateCommandBuffers(dev, &cai, &c), "vkAllocateCommandBuffers(upload)");
    VkCommandBufferBeginInfo bi{VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
    bi.flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT;
    vkBeginCommandBuffer(c, &bi);
    VkImageMemoryBarrier2 b{VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER_2};
    b.srcStageMask = VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT; b.dstStageMask = VK_PIPELINE_STAGE_2_TRANSFER_BIT;
    b.dstAccessMask = VK_ACCESS_2_TRANSFER_WRITE_BIT;
    b.oldLayout = VK_IMAGE_LAYOUT_UNDEFINED; b.newLayout = VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL;
    if (!(x == 0 && y == 0 && w == std::max(1u, t.width >> level) && h == std::max(1u, t.height >> level)))
        b.oldLayout = VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL;     // partial update keeps the rest
    b.image = t.image; b.subresourceRange = {VK_IMAGE_ASPECT_COLOR_BIT, level, 1, 0, 1};
    VkDependencyInfo d{VK_STRUCTURE_TYPE_DEPENDENCY_INFO}; d.imageMemoryBarrierCount = 1; d.pImageMemoryBarriers = &b;
    vkCmdPipelineBarrier2(c, &d);
    VkBufferImageCopy copy{};
    copy.imageSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, level, 0, 1};
    copy.imageOffset = {int32_t(x), int32_t(y), 0}; copy.imageExtent = {w, h, 1};
    vkCmdCopyBufferToImage(c, staging, t.image, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, 1, &copy);
    b.srcStageMask = VK_PIPELINE_STAGE_2_TRANSFER_BIT; b.srcAccessMask = VK_ACCESS_2_TRANSFER_WRITE_BIT;
    b.dstStageMask = VK_PIPELINE_STAGE_2_FRAGMENT_SHADER_BIT | VK_PIPELINE_STAGE_2_VERTEX_SHADER_BIT;
    b.dstAccessMask = VK_ACCESS_2_SHADER_SAMPLED_READ_BIT;
    b.oldLayout = VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL; b.newLayout = VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL;
    vkCmdPipelineBarrier2(c, &d);
    vkEndCommandBuffer(c);
    VkFence f; VkFenceCreateInfo fci{VK_STRUCTURE_TYPE_FENCE_CREATE_INFO};
    vkCreateFence(dev, &fci, nullptr, &f);
    VkSubmitInfo si{VK_STRUCTURE_TYPE_SUBMIT_INFO}; si.commandBufferCount = 1; si.pCommandBuffers = &c;
    check(vkQueueSubmit(queue, 1, &si, f), "vkQueueSubmit(upload)");
    vkWaitForFences(dev, 1, &f, VK_TRUE, UINT64_MAX);
    vkDestroyFence(dev, f, nullptr);
    vkFreeCommandBuffers(dev, pool, 1, &c);
    vkDestroyBuffer(dev, staging, nullptr);
    vkFreeMemory(dev, stagingMemory, nullptr);
}

void destroyTexture(Texture& t) {
    if (!t.image) return;
    vkDeviceWaitIdle(dev);
    vkDestroyImageView(dev, t.view, nullptr); vkDestroyImage(dev, t.image, nullptr); vkFreeMemory(dev, t.memory, nullptr);
    t = Texture{};
}

static void drawFrom(const DrawState& st, const Constants& k, VkBuffer vertices, VkDeviceSize vOff, uint32_t count,
                     const Texture* diffuse, const Texture* lightmap);

void draw(const DrawState& st, const Constants& k, const Vertex* v, uint32_t count,
          const Texture* diffuse, const Texture* lightmap) {
    if (!count) return;
    VkDeviceSize vOff = ringAlloc(vertexRing, VkDeviceSize(count) * sizeof(Vertex), 16);
    std::memcpy(vertexRing.map + vOff, v, size_t(count) * sizeof(Vertex));
    drawFrom(st, k, vertexRing.buffer, vOff, count, diffuse, lightmap);
}

Mesh createMesh(const Vertex* v, uint32_t count) {
    Mesh m;
    if (!count) return m;
    uint64_t size = meshBytes(count);
    for (auto it = meshFree.begin(); it != meshFree.end(); ++it) {
        if (it->second < size) continue;
        m.offset = it->first; m.count = count;
        uint64_t rest = it->second - size;
        meshFree.erase(it);
        if (rest) meshFree[m.offset + size] = rest;
        std::memcpy(meshArena.map + m.offset, v, size_t(count) * sizeof(Vertex));
        return m;
    }
    static bool warned;
    if (!warned) { warned = true; log("GPU mesh arena full: some display lists are dropped"); }
    return m;
}

void freeMesh(Mesh& m) {
    if (m.count) meshRetired.push_back({m.offset, meshBytes(m.count)});
    m = Mesh{};
}

void drawMesh(const DrawState& st, const Constants& k, const Mesh& m, const Texture* diffuse, const Texture* lightmap) {
    if (m.count) drawFrom(st, k, meshArena.buffer, m.offset, m.count, diffuse, lightmap);
}

static void drawFrom(const DrawState& st, const Constants& k, VkBuffer vertices, VkDeviceSize vOff, uint32_t count,
                     const Texture* diffuse, const Texture* lightmap) {
    VkDeviceSize uOff = ringAlloc(uniformRing, sizeof(Constants), uniformAlign);
    std::memcpy(uniformRing.map + uOff, &k, sizeof(Constants));

    vkCmdBindPipeline(cmd, VK_PIPELINE_BIND_POINT_GRAPHICS, pipelineFor(st));
    // D3D's y axis points up: flip with a negative viewport height
    VkViewport vp{st.viewport[0], st.viewport[1] + st.viewport[3], st.viewport[2], -st.viewport[3], 0.0f, 1.0f};
    vkCmdSetViewport(cmd, 0, 1, &vp);
    VkRect2D sc{{0, 0}, {FRAME_WIDTH, FRAME_HEIGHT}};
    vkCmdSetScissor(cmd, 0, 1, &sc);
    vkCmdSetCullMode(cmd, st.cull ? VK_CULL_MODE_BACK_BIT : VK_CULL_MODE_NONE);
    vkCmdSetFrontFace(cmd, st.frontClockwise ? VK_FRONT_FACE_CLOCKWISE : VK_FRONT_FACE_COUNTER_CLOCKWISE);
    vkCmdSetDepthTestEnable(cmd, st.depthTest);
    vkCmdSetDepthWriteEnable(cmd, st.depthWrite);
    vkCmdSetDepthCompareOp(cmd, VkCompareOp(st.depthFunc & 7));
    // D3D's bias is in depth units; Vulkan's in steps of the depth format (about 2^-24)
    vkCmdSetDepthBias(cmd, st.depthBias * 16777216.0f, 0.0f, st.slopeBias);
    vkCmdSetPrimitiveTopology(cmd, st.topology);
    vkCmdSetStencilTestEnable(cmd, st.stencil);
    vkCmdSetStencilOp(cmd, VK_STENCIL_FACE_FRONT_AND_BACK, VK_STENCIL_OP_KEEP, VK_STENCIL_OP_REPLACE, VK_STENCIL_OP_KEEP,
                      VkCompareOp(st.stencilFunc & 7));
    vkCmdSetStencilCompareMask(cmd, VK_STENCIL_FACE_FRONT_AND_BACK, st.stencilReadMask);
    vkCmdSetStencilWriteMask(cmd, VK_STENCIL_FACE_FRONT_AND_BACK, st.stencilWriteMask);
    vkCmdSetStencilReference(cmd, VK_STENCIL_FACE_FRONT_AND_BACK, st.stencilRef);
    float bc[4] = {1, 1, 1, 1}; vkCmdSetBlendConstants(cmd, bc);

    VkDescriptorBufferInfo ub{uniformRing.buffer, uOff, sizeof(Constants)};
    const Texture* d = diffuse && diffuse->image ? diffuse : &white;
    const Texture* l = lightmap && lightmap->image ? lightmap : &white;
    VkDescriptorImageInfo di{samplers[st.sampling & 15], d->view, VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL};
    VkDescriptorImageInfo li{samplers[st.vertexSampling & 15], l->view, VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL};
    VkWriteDescriptorSet w[3]{};
    for (int i = 0; i < 3; i++) { w[i].sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET; w[i].dstBinding = i; w[i].descriptorCount = 1; }
    w[0].descriptorType = VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER; w[0].pBufferInfo = &ub;
    w[1].descriptorType = VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER; w[1].pImageInfo = &di;
    w[2].descriptorType = VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER; w[2].pImageInfo = &li;
    pushDescriptorSet(cmd, VK_PIPELINE_BIND_POINT_GRAPHICS, pipelineLayout, 0, 3, w);
    vkCmdBindVertexBuffers(cmd, 0, 1, &vertices, &vOff);
    vkCmdDraw(cmd, count, 1, 0, 0);
}

void present() {
    vkCmdEndRendering(cmd);
    recording = false;
    barrier(colour.image, VK_IMAGE_ASPECT_COLOR_BIT, VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL,
            VK_PIPELINE_STAGE_2_COLOR_ATTACHMENT_OUTPUT_BIT, VK_ACCESS_2_COLOR_ATTACHMENT_WRITE_BIT,
            VK_PIPELINE_STAGE_2_TRANSFER_BIT, VK_ACCESS_2_TRANSFER_READ_BIT);
    static const char* shotDir = getenv("MCX_SCREENSHOT");
    static const int shotEvery = getenv("MCX_SCREENSHOT_EVERY") ? atoi(getenv("MCX_SCREENSHOT_EVERY")) : 60;
    bool shot = shotDir && shotEvery > 0 && (frames + 1) % shotEvery == 0;
    if (shot) {
        VkBufferImageCopy copy{};
        copy.imageSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1};
        copy.imageExtent = {FRAME_WIDTH, FRAME_HEIGHT, 1};
        vkCmdCopyImageToBuffer(cmd, colour.image, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, readback, 1, &copy);
    }
    // window: scale the frame into the next swapchain image
    uint32_t imageIndex = UINT32_MAX;
    if (window && swapchainStale) createSwapchain();
    if (window && !swapchainStale) {
        VkResult r = vkAcquireNextImageKHR(dev, swapchain, UINT64_MAX, acquired, VK_NULL_HANDLE, &imageIndex);
        if (r == VK_ERROR_OUT_OF_DATE_KHR) { swapchainStale = true; imageIndex = UINT32_MAX; }
        else if (r != VK_SUCCESS && r != VK_SUBOPTIMAL_KHR) fatal("vkAcquireNextImageKHR failed (%d)", int(r));
    }
    if (imageIndex != UINT32_MAX) {
        VkImage target = swapImages[imageIndex];
        barrier(target, VK_IMAGE_ASPECT_COLOR_BIT, VK_IMAGE_LAYOUT_UNDEFINED, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL,
                VK_PIPELINE_STAGE_2_TRANSFER_BIT, 0, VK_PIPELINE_STAGE_2_TRANSFER_BIT, VK_ACCESS_2_TRANSFER_WRITE_BIT);
        // keep the 16:9 frame's aspect ratio inside the window
        float scale = std::min(float(swapExtent.width) / FRAME_WIDTH, float(swapExtent.height) / FRAME_HEIGHT);
        int32_t w = int32_t(FRAME_WIDTH * scale), h = int32_t(FRAME_HEIGHT * scale);
        int32_t x = (int32_t(swapExtent.width) - w) / 2, y = (int32_t(swapExtent.height) - h) / 2;
        VkClearColorValue black{};
        VkImageSubresourceRange range{VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1};
        vkCmdClearColorImage(cmd, target, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, &black, 1, &range);
        VkImageBlit blit{};
        blit.srcSubresource = blit.dstSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1};
        blit.srcOffsets[1] = {int32_t(FRAME_WIDTH), int32_t(FRAME_HEIGHT), 1};
        blit.dstOffsets[0] = {x, y, 0}; blit.dstOffsets[1] = {x + w, y + h, 1};
        vkCmdBlitImage(cmd, colour.image, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, target, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, 1, &blit, VK_FILTER_LINEAR);
        barrier(target, VK_IMAGE_ASPECT_COLOR_BIT, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, VK_IMAGE_LAYOUT_PRESENT_SRC_KHR,
                VK_PIPELINE_STAGE_2_TRANSFER_BIT, VK_ACCESS_2_TRANSFER_WRITE_BIT, VK_PIPELINE_STAGE_2_BOTTOM_OF_PIPE_BIT, 0);
    }
    check(vkEndCommandBuffer(cmd), "vkEndCommandBuffer");
    VkPipelineStageFlags waitStage = VK_PIPELINE_STAGE_TRANSFER_BIT;
    VkSubmitInfo si{VK_STRUCTURE_TYPE_SUBMIT_INFO};
    si.commandBufferCount = 1; si.pCommandBuffers = &cmd;
    if (imageIndex != UINT32_MAX) {
        si.waitSemaphoreCount = 1; si.pWaitSemaphores = &acquired; si.pWaitDstStageMask = &waitStage;
        si.signalSemaphoreCount = 1; si.pSignalSemaphores = &rendered;
    }
    check(vkQueueSubmit(queue, 1, &si, fence), "vkQueueSubmit");
    if (imageIndex != UINT32_MAX) {
        VkPresentInfoKHR pi{VK_STRUCTURE_TYPE_PRESENT_INFO_KHR};
        pi.waitSemaphoreCount = 1; pi.pWaitSemaphores = &rendered;
        pi.swapchainCount = 1; pi.pSwapchains = &swapchain; pi.pImageIndices = &imageIndex;
        VkResult r = vkQueuePresentKHR(queue, &pi);
        if (r == VK_ERROR_OUT_OF_DATE_KHR || r == VK_SUBOPTIMAL_KHR) swapchainStale = true;
    }
    check(vkWaitForFences(dev, 1, &fence, VK_TRUE, UINT64_MAX), "vkWaitForFences");
    vkResetFences(dev, 1, &fence);
    releaseRetired();       // the frame is done: freed meshes can be reused
    frames++;
    if (shot) writeScreenshot();
    // headless: pace frames to 60 Hz as the display would (MCX_UNCAPPED=1: as fast as possible);
    // windowed, the FIFO swapchain paces them
    static const bool uncapped = getenv("MCX_UNCAPPED") != nullptr;
    if (!window && !uncapped) {
        static auto next = std::chrono::steady_clock::now();
        next += std::chrono::microseconds(16667);
        auto now = std::chrono::steady_clock::now();
        if (next > now) std::this_thread::sleep_until(next); else next = now;
    }
    beginFrame();
}

} // namespace mcx::gpu
