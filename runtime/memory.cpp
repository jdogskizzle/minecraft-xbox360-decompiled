// Guest address space: one 4 GB host reservation (pages are only backed when touched), the
// recompiled-function table after the image, and two simple first-fit heaps.
#include "heap_check.h"
#include "guest.h"
#include <sys/mman.h>
#include <unistd.h>
#include <cstring>
#include <map>
#include <mutex>
#include <unordered_map>
#include <vector>

namespace mcx {

uint8_t* g_base;
constexpr uint32_t PHYSICAL_SIZE = 0x20000000;

namespace {
struct Heap {
    std::mutex lock;
    std::map<uint32_t, uint32_t> freeBlocks;            // address -> size
    std::unordered_map<uint32_t, uint32_t> used;        // address -> size
    // freed blocks up to 4 KB are kept per 16-byte size class and reused first
    static constexpr uint32_t SMALL_LIMIT = 4096;
    std::vector<uint32_t> small[SMALL_LIMIT / 16 + 1];
    void init(uint32_t lo, uint32_t hi) { freeBlocks[lo] = hi - lo; }
    uint32_t alloc(uint32_t size, uint32_t align) {
        size = (size + 15) & ~15u; if (!size) size = 16;
        std::lock_guard g(lock);
        if (size <= SMALL_LIMIT && align <= 16 && !small[size / 16].empty()) {
            uint32_t a = small[size / 16].back(); small[size / 16].pop_back();
            used[a] = size;
            std::memset(g_base + a, 0, size);
            return a;
        }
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
    // the state of the heap, for the harness to go back to
    struct State { std::map<uint32_t, uint32_t> freeBlocks; std::unordered_map<uint32_t, uint32_t> used; std::vector<uint32_t> small[SMALL_LIMIT / 16 + 1]; };
    void keep(State& state) {
        std::lock_guard g(lock);
        state.freeBlocks = freeBlocks; state.used = used;
        for (size_t i = 0; i < std::size(small); i++) state.small[i] = small[i];
    }
    void goBack(const State& state) {
        std::lock_guard g(lock);
        freeBlocks = state.freeBlocks; used = state.used;
        for (size_t i = 0; i < std::size(small); i++) small[i] = state.small[i];
    }
    bool owns(uint32_t a) { std::lock_guard g(lock); return used.count(a); }
    void free(uint32_t a) {
        std::lock_guard g(lock);
        auto u = used.find(a); if (u == used.end()) return;
        uint32_t start = a, size = u->second; used.erase(u);
        if (size <= SMALL_LIMIT) { small[size / 16].push_back(start); return; }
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
Heap virtualHeap, physicalHeap, gameHeap;
Heap::State keptVirtual, keptPhysical, keptGame;
} // namespace

// For the harness, which undoes what a run did: the same allocations afterwards lead to the same addresses.
void keepHeaps() { virtualHeap.keep(keptVirtual); physicalHeap.keep(keptPhysical); gameHeap.keep(keptGame); }
void putHeapsBack() { virtualHeap.goBack(keptVirtual); physicalHeap.goBack(keptPhysical); gameHeap.goBack(keptGame); }

static constexpr size_t ADDRESS_SPACE = 0x100000000ull, BEYOND_END = 0x10000;      // the guest's 4 GB, and a gap after them
static int physicalMemory = -1;      // the memory object behind the three mirrors

void memoryInit() {
    void* p = mmap(nullptr, ADDRESS_SPACE + BEYOND_END, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE, -1, 0);
    if (p == MAP_FAILED) fatal("cannot reserve the 4 GB guest address space");
    g_base = static_cast<uint8_t*>(p);
    mprotect(g_base + ADDRESS_SPACE, BEYOND_END, PROT_NONE);
    // physical memory (512 MB) is visible at three mirrors on the console: 0xA0000000 (64 KB
    // pages), 0xC0000000 (16 MB pages) and 0xE0000000 (4 KB pages). Code converts between them
    // (MmGetPhysicalAddress and back), so all three map one shared memory object.
    int fd = memfd_create("mcx-physical", 0);
    if (fd < 0 || ftruncate(fd, PHYSICAL_SIZE) != 0) fatal("cannot create the physical memory object");
    for (uint32_t mirror : {0xA0000000u, 0xC0000000u, 0xE0000000u})
        if (mmap(g_base + mirror, PHYSICAL_SIZE, PROT_READ | PROT_WRITE, MAP_SHARED | MAP_FIXED, fd, 0) == MAP_FAILED)
            fatal("cannot map physical memory at 0x%08X", mirror);
    physicalMemory = fd;
    // first 64 KB stays unused so null-pointer bugs are visible; image is at 0x82000000,
    // the function table follows it (PPC_LOOKUP_FUNC)
    virtualHeap.init(0x40000000, 0x60000000);      // NtAllocateVirtualMemory, stacks, kernel objects
    gameHeap.init(0x60000000, 0x80000000);         // the game's heaps (heap.cpp)
    physicalHeap.init(0xA0000000, 0xA0000000 + PHYSICAL_SIZE);
}

// The console's addresses wrap around after the last one to address 0, where the harness keeps zeros: gives code that
// reads a field of an object at the very end of memory the same zeros.
void openBeyondEnd() { mprotect(g_base + ADDRESS_SPACE, BEYOND_END, PROT_READ | PROT_WRITE); }
// what a test wrote through a small number that was meant to be a pointer, a negative or a positive one
void clearEndsOfMemory() {
    constexpr size_t PAGE = 0x1000;
    std::memset(g_base + ADDRESS_SPACE - PAGE, 0, PAGE + BEYOND_END);
    std::memset(g_base, 0, PAGE);
}

// The table with the address of every function lies in the guest's address space, behind the game's image. A copy of a
// random, enormous length would overwrite it and the memory of the test with it: writing there ends the run instead.
constexpr uint32_t FUNCTION_TABLE = PPC_IMAGE_BASE + PPC_IMAGE_SIZE, FUNCTION_TABLE_SIZE = PPC_CODE_SIZE * 2;
bool inFunctionTable(uint32_t address) { return address >= FUNCTION_TABLE && address - FUNCTION_TABLE < FUNCTION_TABLE_SIZE; }
void protectFunctionTable() {
    constexpr uint32_t PAGE = 0x1000;
    uint32_t first = (FUNCTION_TABLE + PAGE - 1) & ~(PAGE - 1), end = (FUNCTION_TABLE + FUNCTION_TABLE_SIZE) & ~(PAGE - 1);
    mprotect(g_base + first, end - first, PROT_READ);
}

// From here on, a copy of the process (fork) has its own physical memory instead of sharing it, so that what a test
// run writes there does not reach the next one. The mirrors no longer show each other's changes.
void separatePhysicalMemory() {
    for (uint32_t mirror : {0xA0000000u, 0xC0000000u, 0xE0000000u})
        if (mmap(g_base + mirror, PHYSICAL_SIZE, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_FIXED, physicalMemory, 0) == MAP_FAILED)
            fatal("cannot map physical memory at 0x%08X", mirror);
}

uint32_t alloc(uint32_t size, uint32_t align, bool physical) {
    uint32_t a = (physical ? physicalHeap : virtualHeap).alloc(size, align < 16 ? 16 : align);
    if (!a) fatal("guest heap exhausted (%u bytes, %s)", size, physical ? "physical" : "virtual");
    return a;
}

void free(uint32_t a) { (physicalHeap.owns(a) ? physicalHeap : virtualHeap).free(a); }
uint32_t heapAlloc(uint32_t size) {
    uint32_t a = gameHeap.alloc(heapcheck::wanted() ? heapcheck::sizeWithGuard(size) : size, 16);
    if (!a) fatal("game heap exhausted (%u bytes)", size);
    if (heapcheck::wanted()) heapcheck::made(a, size);
    return a;
}
void heapFree(uint32_t a) {
    if (!heapcheck::wanted()) { gameHeap.free(a); return; }
    for (uint32_t old : heapcheck::release(a)) gameHeap.free(old);
}
uint32_t heapSize(uint32_t a) { return heapcheck::wanted() ? heapcheck::size(a) : gameHeap.sizeOf(a); }

bool allocContaining(uint32_t a, uint32_t& base, uint32_t& size) {
    return virtualHeap.containing(a, base, size) || physicalHeap.containing(a, base, size);
}
bool gameHeapContaining(uint32_t a, uint32_t& base, uint32_t& size) { return gameHeap.containing(a, base, size); }
uint32_t allocSize(uint32_t a) { uint32_t s = virtualHeap.sizeOf(a); return s ? s : physicalHeap.sizeOf(a); }

} // namespace mcx
