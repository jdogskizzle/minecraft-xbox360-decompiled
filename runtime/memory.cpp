// Guest address space: one 4 GB host reservation (pages are only backed when touched), the
// recompiled-function table after the image, and two simple first-fit heaps.
#include "guest.h"
#include <sys/mman.h>
#include <cstring>
#include <map>
#include <mutex>
#include <unordered_map>

namespace mcx {

uint8_t* g_base;

namespace {
struct Heap {
    std::mutex lock;
    std::map<uint32_t, uint32_t> freeBlocks;            // address -> size
    std::unordered_map<uint32_t, uint32_t> used;        // address -> size
    void init(uint32_t lo, uint32_t hi) { freeBlocks[lo] = hi - lo; }
    uint32_t alloc(uint32_t size, uint32_t align) {
        size = (size + 15) & ~15u; if (!size) size = 16;
        std::lock_guard g(lock);
        for (auto it = freeBlocks.begin(); it != freeBlocks.end(); ++it) {
            uint32_t start = (it->first + align - 1) & ~(align - 1), pad = start - it->first;
            if (it->second < pad + size) continue;
            uint32_t blockStart = it->first, blockSize = it->second;
            freeBlocks.erase(it);
            if (pad) freeBlocks[blockStart] = pad;
            if (blockSize > pad + size) freeBlocks[start + size] = blockSize - pad - size;
            used[start] = size;
            std::memset(g_base + start, 0, size);
            return start;
        }
        return 0;
    }
    bool owns(uint32_t a) { std::lock_guard g(lock); return used.count(a); }
    void free(uint32_t a) {
        std::lock_guard g(lock);
        auto u = used.find(a); if (u == used.end()) return;
        uint32_t start = a, size = u->second; used.erase(u);
        auto next = freeBlocks.lower_bound(start);
        if (next != freeBlocks.end() && start + size == next->first) { size += next->second; next = freeBlocks.erase(next); }
        if (next != freeBlocks.begin()) {
            auto prev = std::prev(next);
            if (prev->first + prev->second == start) { prev->second += size; return; }
        }
        freeBlocks[start] = size;
    }
    bool containing(uint32_t a, uint32_t& base, uint32_t& size) {
        std::lock_guard g(lock);
        for (auto& [b, sz] : used) if (a >= b && a < b + sz) { base = b; size = sz; return true; }
        return false;
    }
    uint32_t sizeOf(uint32_t a) { std::lock_guard g(lock); auto u = used.find(a); return u == used.end() ? 0 : u->second; }
};
Heap virtualHeap, physicalHeap;
} // namespace

void memoryInit() {
    void* p = mmap(nullptr, 0x100000000ull, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE, -1, 0);
    if (p == MAP_FAILED) fatal("cannot reserve the 4 GB guest address space");
    g_base = static_cast<uint8_t*>(p);
    // first 64 KB stays unused so null-pointer bugs are visible; image is at 0x82000000,
    // the function table follows it (PPC_LOOKUP_FUNC)
    virtualHeap.init(0x40000000, 0x80000000);
    physicalHeap.init(0xA0000000, 0xC0000000);
}

uint32_t alloc(uint32_t size, uint32_t align, bool physical) {
    uint32_t a = (physical ? physicalHeap : virtualHeap).alloc(size, align < 16 ? 16 : align);
    if (!a) fatal("guest heap exhausted (%u bytes, %s)", size, physical ? "physical" : "virtual");
    return a;
}

void free(uint32_t a) { (physicalHeap.owns(a) ? physicalHeap : virtualHeap).free(a); }
bool allocContaining(uint32_t a, uint32_t& base, uint32_t& size) {
    return virtualHeap.containing(a, base, size) || physicalHeap.containing(a, base, size);
}
uint32_t allocSize(uint32_t a) { uint32_t s = virtualHeap.sizeOf(a); return s ? s : physicalHeap.sizeOf(a); }

} // namespace mcx
