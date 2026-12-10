// Critical sections. The guest RTL_CRITICAL_SECTION keeps its fields up to date (code may read
// them), while a host recursive mutex per guest address does the locking.
#include "guest.h"
#include "thread.h"
#include <mutex>
#include <shared_mutex>
#include <unordered_map>

using namespace mcx;

namespace {
constexpr uint32_t CS_LOCK_COUNT = 0x10, CS_RECURSION = 0x14, CS_OWNER = 0x18;

std::shared_mutex tableLock;
std::unordered_map<uint32_t, std::recursive_mutex*> mutexes;

std::recursive_mutex& mutexFor(uint32_t cs) {
    { std::shared_lock r(tableLock); auto it = mutexes.find(cs); if (it != mutexes.end()) return *it->second; }
    std::unique_lock w(tableLock);
    auto& m = mutexes[cs];
    if (!m) m = new std::recursive_mutex;
    return *m;
}

void initCs(uint32_t cs) {
    store32(cs + CS_LOCK_COUNT, 0xFFFFFFFF); store32(cs + CS_RECURSION, 0); store32(cs + CS_OWNER, 0);
    mutexFor(cs);
}
void entered(uint32_t cs) {
    store32(cs + CS_OWNER, currentThread()->kthread);
    store32(cs + CS_RECURSION, load32(cs + CS_RECURSION) + 1);
    store32(cs + CS_LOCK_COUNT, load32(cs + CS_LOCK_COUNT) + 1);
}
} // namespace

MCX_IMPORT(RtlInitializeCriticalSection) { initCs(ctx.r3.u32); }
MCX_IMPORT(RtlInitializeCriticalSectionAndSpinCount) { initCs(ctx.r3.u32); ctx.r3.u64 = STATUS_SUCCESS; }
MCX_IMPORT(RtlEnterCriticalSection) { mutexFor(ctx.r3.u32).lock(); entered(ctx.r3.u32); }
MCX_IMPORT(RtlTryEnterCriticalSection) {
    uint32_t cs = ctx.r3.u32;
    bool got = mutexFor(cs).try_lock();
    if (got) entered(cs);
    ctx.r3.u64 = got;
}
MCX_IMPORT(RtlLeaveCriticalSection) {
    uint32_t cs = ctx.r3.u32, rec = load32(cs + CS_RECURSION) - 1;
    store32(cs + CS_RECURSION, rec);
    store32(cs + CS_LOCK_COUNT, load32(cs + CS_LOCK_COUNT) - 1);
    if (rec == 0) store32(cs + CS_OWNER, 0);
    mutexFor(cs).unlock();
}
