// Finds who spoils the game's memory (MCX_HEAP_CHECK=1): a block released twice, written past its end or written after its
// release is reported with the functions that led there. Released blocks are filled with junk and only given out again
// after MCX_HEAP_CHECK_MEGABYTES more have been released; a watcher looks at all blocks again and again and ends the run with what
// every thread is doing at the first damage; MCX_HEAP_CHECK_RELEASERS=1 also remembers
// who released each block, MCX_HEAP_CHECK_MAKERS=1 who asked for it (both slow).
#include "heap_check.h"
#include "guest.h"
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <execinfo.h>
#include <chrono>
#include <csignal>
#include <map>
#include <mutex>
#include <thread>
#include <unistd.h>
#include <vector>

namespace mcx::heapcheck {

namespace {
constexpr uint32_t GUARD = 16;                    // bytes behind each block that nobody may write
constexpr uint8_t GUARD_FILL = 0xA7, RELEASED_FILL = 0xDD;
constexpr uint32_t SHOWN = 160;                   // bytes of a spoiled block to print
constexpr int FRAMES = 14, MOST_REPORTS = 40;
constexpr size_t DEFAULT_MEGABYTES = 64;

struct Chain { int count = 0; void* frames[FRAMES]; void take() { count = backtrace(frames, FRAMES); } };
struct Block { uint32_t size; Chain maker, releaser; };

std::mutex lock;
std::map<uint32_t, Block> living, released;       // by address
std::deque<uint32_t> waiting;                     // released, oldest first
size_t waitingBytes;
int reports;

uint32_t rounded(uint32_t size) { return size ? (size + 15) & ~15u : 16; }

void show(const char* what, const Chain& chain) {
    if (!chain.count) return;
    std::fprintf(stderr, "[mcx]   %s\n", what);
    std::fflush(stderr);
    backtrace_symbols_fd(chain.frames, chain.count, 2);
}
void report(const char* what, uint32_t at, const Block* block) {
    if (reports++ >= MOST_REPORTS) return;
    std::fprintf(stderr, "[mcx] heap: %s: 0x%08X (%u bytes)\n", what, at, block ? block->size : 0);
    Chain now; now.take();
    show("found here:", now);
    if (block) {
        std::fprintf(stderr, "[mcx]   it holds:");
        for (uint32_t i = 0; i < rounded(block->size) && i < SHOWN; i += 4) std::fprintf(stderr, " %02X%02X%02X%02X", g_base[at + i], g_base[at + i + 1], g_base[at + i + 2], g_base[at + i + 3]);
        std::fputc('\n', stderr);
    }
    if (block) { show("made by:", block->maker); show("released by:", block->releaser); }
}
bool filledWith(uint32_t at, uint32_t size, uint8_t value) {
    for (uint32_t i = 0; i < size; i++) if (g_base[at + i] != value) return false;
    return true;
}
size_t limit() {
    static const size_t bytes = (getenv("MCX_HEAP_CHECK_MEGABYTES") ? std::atoi(getenv("MCX_HEAP_CHECK_MEGABYTES")) : DEFAULT_MEGABYTES) << 20;
    return bytes;
}
// Looks through the released blocks and the guards of the living ones, a few at a time.
void watch() {
    constexpr int AT_ONCE = 500;
    constexpr auto PAUSE = std::chrono::microseconds(500);          // for the program, which needs the lock too
    uint32_t next[2] = {0, 0};
    for (;;) {
        for (int kind = 0; kind < 2; kind++) {
            std::lock_guard g(lock);
            auto& blocks = kind ? living : released;
            auto at = blocks.lower_bound(next[kind]);
            for (int i = 0; i < AT_ONCE && at != blocks.end(); i++, ++at) {
                uint32_t size = rounded(at->second.size);
                if (kind ? filledWith(at->first + size, GUARD, GUARD_FILL) : filledWith(at->first, size, RELEASED_FILL)) continue;
                report(kind ? "written past its end" : "written after its release", at->first, &at->second);
                kill(getpid(), SIGINT);                      // prints every thread
                return;
            }
            next[kind] = at == blocks.end() ? 0 : at->first;
        }
        std::this_thread::sleep_for(PAUSE);
    }
}
bool rememberReleasers() { static const bool wanted = getenv("MCX_HEAP_CHECK_RELEASERS"); return wanted; }
bool rememberMakers() { static const bool wanted = getenv("MCX_HEAP_CHECK_MAKERS"); return wanted; }
} // namespace

bool wanted() { static const bool w = getenv("MCX_HEAP_CHECK"); return w; }

uint32_t sizeWithGuard(uint32_t size) { return rounded(size) + GUARD; }

void made(uint32_t at, uint32_t size) {
    std::memset(g_base + at + rounded(size), GUARD_FILL, GUARD);
    Block block{size, {}, {}};
    if (rememberMakers()) block.maker.take();
    static const bool watching = [] { std::thread(watch).detach(); return true; }();
    (void)watching;
    std::lock_guard g(lock);
    living[at] = block;
}

uint32_t size(uint32_t at) {
    std::lock_guard g(lock);
    auto found = living.find(at);
    return found == living.end() ? 0 : rounded(found->second.size);
}

std::vector<uint32_t> release(uint32_t at) {
    Chain now;
    if (rememberReleasers()) now.take();
    std::vector<uint32_t> free;
    std::lock_guard g(lock);
    auto found = living.find(at);
    if (found == living.end()) {
        auto before = released.find(at);
        if (before != released.end()) report("released twice", at, &before->second);          // else a block of the runtime's own heap: pictures it decodes for the game
        return free;
    }
    Block block = found->second;
    block.releaser = now;
    living.erase(found);
    if (!filledWith(at + rounded(block.size), GUARD, GUARD_FILL)) report("written past its end", at, &block);
    std::memset(g_base + at, RELEASED_FILL, rounded(block.size));
    released[at] = block;
    waiting.push_back(at);
    waitingBytes += rounded(block.size);
    while (waitingBytes > limit()) {
        uint32_t oldest = waiting.front();
        waiting.pop_front();
        Block& old = released[oldest];
        waitingBytes -= rounded(old.size);
        if (!filledWith(oldest, rounded(old.size), RELEASED_FILL)) report("written after its release", oldest, &old);
        released.erase(oldest);
        free.push_back(oldest);
    }
    return free;
}

void describe(uint32_t address) {
    std::lock_guard g(lock);
    for (auto* blocks : {&released, &living}) {
        auto next = blocks->upper_bound(address);
        if (next == blocks->begin()) continue;
        auto& [at, block] = *std::prev(next);
        if (address - at >= rounded(block.size)) continue;
        std::fprintf(stderr, "[mcx] heap: 0x%08X is in a%s block of %u bytes at 0x%08X\n", address, blocks == &released ? " released" : "", block.size, at);
        show("made by:", block.maker); show("released by:", block.releaser);
    }
}

} // namespace mcx::heapcheck
