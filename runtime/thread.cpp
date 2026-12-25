#include "thread.h"
#include <sys/mman.h>
#include <csignal>
#include <memory>
#include <pthread.h>
#include <atomic>
#include <algorithm>
#include <cstring>
#include <mutex>
#include <vector>

namespace mcx {

constexpr uint32_t TLS_SLOTS = 64;                 // XEX TLS info: 64 slots, no static data

namespace {
thread_local GuestThread* t_current;
std::atomic<uint32_t> nextThreadId{0x10};

// processor control region (r13) and kernel thread fields the game reads
constexpr uint32_t EXTRA_STACK = 0x80000, CLOSED_PAGE = 0x1000;
constexpr uint32_t PCR_SIZE = 0x2D8, PCR_TLS = 0x0, PCR_STACK_BASE = 0x70, PCR_STACK_END = 0x74,
                   PCR_CURRENT_THREAD = 0x100, PCR_CURRENT_CPU = 0x10C;
constexpr uint32_t KTHREAD_SIZE = 0x200, KTHREAD_STACK_BASE = 0x5C, KTHREAD_STACK_LIMIT = 0x60,
                   KTHREAD_TLS = 0x68, KTHREAD_ID = 0x14C;
} // namespace

namespace { std::mutex registryLock; std::vector<GuestThread*> registry; }

GuestThread* currentThread() { return t_current; }

void dumpThreads() {
    std::lock_guard g(registryLock);
    for (GuestThread* t : registry)
        std::fprintf(stderr, "[mcx]   thread %u: lr 0x%08X r1 0x%08X\n", t->id, uint32_t(t->ctx.lr), t->ctx.r1.u32);
}
void setCurrentThread(GuestThread* t) {
    t_current = t;
    // a fault is reported on a stack of its own: the thread's may be what is used up
    constexpr size_t FAULT_STACK_SIZE = 256 * 1024;
    static thread_local std::unique_ptr<char[]> faultStack;
    if (faultStack) return;
    faultStack = std::make_unique<char[]>(FAULT_STACK_SIZE);
    const stack_t stack{faultStack.get(), 0, FAULT_STACK_SIZE};
    sigaltstack(&stack, nullptr);
}

void setupThread(GuestThread& t, uint32_t stackSize) {
    t.id = nextThreadId++;
    // rewritten methods use more of the stack than the game's own: extra room, and below it a page nobody may touch
    t.stackSize = (stackSize < 0x10000 ? 0x10000 : (stackSize + 0xFFF) & ~0xFFFu) + EXTRA_STACK;
    t.stack = alloc(t.stackSize + CLOSED_PAGE, CLOSED_PAGE) + CLOSED_PAGE;
    mprotect(g_base + t.stack - CLOSED_PAGE, CLOSED_PAGE, PROT_NONE);
    t.tls = alloc(TLS_SLOTS * 4);
    t.pcr = alloc(PCR_SIZE);
    t.kthread = alloc(KTHREAD_SIZE);
    uint32_t top = t.stack + t.stackSize;
    store32(t.pcr + PCR_TLS, t.tls);
    store32(t.pcr + PCR_STACK_BASE, top);
    store32(t.pcr + PCR_STACK_END, t.stack);
    store32(t.pcr + PCR_CURRENT_THREAD, t.kthread);
    store8(t.pcr + PCR_CURRENT_CPU, uint8_t(t.id % 6));
    store32(t.kthread + KTHREAD_STACK_BASE, top);
    store32(t.kthread + KTHREAD_STACK_LIMIT, t.stack);
    store32(t.kthread + KTHREAD_TLS, t.tls);
    store32(t.kthread + KTHREAD_ID, t.id);
    std::memset(&t.ctx, 0, sizeof t.ctx);
    // the FPSCR emulation caches the host's MXCSR and writes it back on flush-mode changes:
    // start from the x86 default (all floating-point exceptions masked), never from zero
    t.ctx.fpscr.csr = 0x1F80;
    t.ctx.r1.u64 = top - 0x100;                    // leave a small red zone at the top
    t.ctx.r13.u64 = t.pcr;
    std::lock_guard g(registryLock);
    registry.push_back(&t);
}

void startHostThread(std::function<void()> fn, bool join) {
    pthread_attr_t attr;
    pthread_attr_init(&attr);
    pthread_attr_setstacksize(&attr, 64u << 20);
    auto* heapFn = new std::function<void()>(std::move(fn));
    pthread_t th;
    if (pthread_create(&th, &attr, [](void* p) -> void* {
            auto* f = static_cast<std::function<void()>*>(p); (*f)(); delete f; return nullptr;
        }, heapFn) != 0)
        fatal("pthread_create failed");
    pthread_attr_destroy(&attr);
    if (join) pthread_join(th, nullptr); else pthread_detach(th);
}

void releaseThreadMemory(GuestThread& t) {
    {
        std::lock_guard g(registryLock);
        registry.erase(std::remove(registry.begin(), registry.end(), &t), registry.end());
    }
    mprotect(g_base + t.stack - CLOSED_PAGE, CLOSED_PAGE, PROT_READ | PROT_WRITE);
    free(t.stack - CLOSED_PAGE); free(t.tls); free(t.pcr);
    t.stack = t.tls = t.pcr = 0;
}

void call(PPCContext& ctx, uint32_t guestFunction) {
    PPCFunc* f = PPC_LOOKUP_FUNC(g_base, guestFunction);
    if (!f) fatal("call to 0x%08X: no recompiled function there", guestFunction);
    f(ctx, g_base);
}

} // namespace mcx

// ---- imports: threads and thread-local storage ----
using namespace mcx;

MCX_IMPORT(KeTlsAlloc) {
    static std::atomic<uint32_t> next{0};
    uint32_t slot = next++;
    ctx.r3.u64 = slot < TLS_SLOTS ? slot : 0xFFFFFFFF;
}
MCX_IMPORT(KeTlsFree) { ctx.r3.u64 = 1; }
MCX_IMPORT(KeTlsGetValue) {
    uint32_t slot = ctx.r3.u32;
    ctx.r3.u64 = slot < TLS_SLOTS ? load32(currentThread()->tls + slot * 4) : 0;
}
MCX_IMPORT(KeTlsSetValue) {
    uint32_t slot = ctx.r3.u32;
    if (slot < TLS_SLOTS) store32(currentThread()->tls + slot * 4, ctx.r4.u32);
    ctx.r3.u64 = slot < TLS_SLOTS;
}
