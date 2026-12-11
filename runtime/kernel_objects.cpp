// Kernel objects (events, semaphores, mutants, timers, threads), handles and waits.
//
// Every object is a host object; waits are satisfied under one global lock and condition
// variable (simple, and correct for wait-any and wait-all). Handles index a table; guest
// dispatcher objects (a KEVENT in guest memory, passed to Ke* functions) are mapped to host
// objects by their address, created on first use from the type and state in their header.
#include "guest.h"
#include "thread.h"
#include "objects.h"
#include <chrono>
#include <condition_variable>
#include <memory>
#include <mutex>
#include <thread>
#include <unordered_map>
#include <vector>
#include <map>
#include <cstdlib>

using namespace mcx;

namespace mcx {
extern std::mutex tableLock;
extern std::unordered_map<uint32_t, std::shared_ptr<Object>> handles;
extern std::unordered_map<uint32_t, std::shared_ptr<Object>> guestObjects;    // guest dispatcher address -> object
}

namespace {

struct Semaphore : Object {
    int32_t count, limit;
    Semaphore(int32_t c, int32_t l) : count(c), limit(l) {}
    bool signalled(uint32_t) override { return count > 0; }
    void acquire(uint32_t) override { count--; }
};

struct Mutant : Object {
    uint32_t owner = 0, recursion = 0;
    bool signalled(uint32_t t) override { return owner == 0 || owner == t; }
    void acquire(uint32_t t) override { owner = t; recursion++; }
};

struct Timer : Object {
    bool manual, state = false;
    Clock::time_point due = Clock::time_point::max();
    Clock::duration period{};
    explicit Timer(bool manual) : manual(manual) {}
    void update() {
        if (due != Clock::time_point::max() && Clock::now() >= due) {
            state = true;
            due = period.count() ? due + period : Clock::time_point::max();
        }
    }
    bool signalled(uint32_t) override { update(); return state; }
    void acquire(uint32_t) override { if (!manual) state = false; }
    Clock::time_point wakeAt() override { return due; }
};

struct Thread : Object {
    GuestThread guest;
    bool finished = false, suspended = false;
    uint32_t exitCode = 0;
    bool signalled(uint32_t) override { return finished; }
};

thread_local std::shared_ptr<Thread> t_self;

// Guest dispatcher header: u8 type at +0, s32 signal state at +4.
std::shared_ptr<Object> byGuestObject(uint32_t a) {
    std::lock_guard g(tableLock);
    auto& o = guestObjects[a];
    if (!o) {
        uint8_t type = load8(a);
        int32_t state = int32_t(load32(a + 4));
        switch (type) {
        case 0: case 1: o = std::make_shared<Event>(type == 0, state != 0); break;
        case 2: o = std::make_shared<Mutant>(); break;
        case 5: o = std::make_shared<Semaphore>(state, int32_t(load32(a + 0x10))); break;
        case 8: case 9: o = std::make_shared<Timer>(type == 8); break;
        default: log("wait on guest object 0x%08X of unknown type %u: treated as an event", a, type);
                 o = std::make_shared<Event>(true, state != 0);
        }
        o->guestObject = a;
    }
    return o;
}

// LARGE_INTEGER timeout: null = forever, negative = relative, positive = absolute (FILETIME)
Clock::time_point deadline(uint32_t timeoutPtr) {
    if (!timeoutPtr) return Clock::time_point::max();
    int64_t t = int64_t(load64(timeoutPtr));
    if (t < 0) return Clock::now() + std::chrono::nanoseconds(-t * 100);
    using namespace std::chrono;
    int64_t nowFt = duration_cast<nanoseconds>(system_clock::now().time_since_epoch()).count() / 100 + 116444736000000000ll;
    // zero or a time already past: due now (t - nowFt would overflow in nanoseconds)
    return t <= nowFt ? Clock::now() : Clock::now() + nanoseconds((t - nowFt) * 100);
}

std::shared_ptr<Object> currentThreadObject();
uint32_t selfId() { return currentThread() ? currentThread()->id : 0; }

uint32_t wait(const std::vector<std::shared_ptr<Object>>& objs, bool all, Clock::time_point until) {
    for (auto& o : objs) if (!o) return STATUS_INVALID_HANDLE;
    uint32_t me = selfId();
    std::unique_lock l(waitLock);
    for (;;) {
        if (all) {
            bool ok = true;
            for (auto& o : objs) ok = ok && o->signalled(me);
            if (ok) { for (auto& o : objs) o->acquire(me); return STATUS_SUCCESS; }
        } else {
            for (size_t i = 0; i < objs.size(); i++)
                if (objs[i]->signalled(me)) { objs[i]->acquire(me); return STATUS_SUCCESS + uint32_t(i); }
        }
        auto wake = until;
        for (auto& o : objs) wake = std::min(wake, o->wakeAt());
        if (Clock::now() >= until) return STATUS_TIMEOUT;
        if (wake == Clock::time_point::max()) waitCv.wait(l);
        else waitCv.wait_until(l, wake);
    }
}


struct ThreadExit {};
std::shared_ptr<Object> currentThreadObject() { return t_self; }

} // namespace

namespace mcx {
std::mutex waitLock;
std::condition_variable waitCv;
std::mutex tableLock;
std::unordered_map<uint32_t, std::shared_ptr<Object>> handles;
std::unordered_map<uint32_t, std::shared_ptr<Object>> guestObjects;
uint32_t nextHandle = 0x1000;

uint32_t newHandle(std::shared_ptr<Object> o) {
    std::lock_guard g(tableLock);
    uint32_t h = nextHandle; nextHandle += 4;
    handles[h] = std::move(o);
    return h;
}

std::shared_ptr<Object> byHandle(uint32_t h) {
    if (h == CURRENT_THREAD) return currentThreadObject();
    std::lock_guard g(tableLock);
    auto it = handles.find(h);
    return it == handles.end() ? nullptr : it->second;
}

} // namespace mcx

// ---- threads ----

// ExCreateThread(handle*, stackSize, threadId*, xapiStartup, startAddress, startContext, flags)
MCX_IMPORT(ExCreateThread) {
    uint32_t handlePtr = ctx.r3.u32, stackSize = ctx.r4.u32, idPtr = ctx.r5.u32, startup = ctx.r6.u32,
             start = ctx.r7.u32, context = ctx.r8.u32, flags = ctx.r9.u32;
    {   // MCX_TRACE_THREADS=1: log thread creation (start routine and context)
        static const bool trace = getenv("MCX_TRACE_THREADS") != nullptr;
        static std::mutex m; static std::map<uint32_t, int> counts;
        if (trace) {
            std::lock_guard g(m);
            int n = ++counts[start];
            if (n <= 3 || (n & (n - 1)) == 0)
                log("ExCreateThread #%d of start 0x%08X (startup 0x%08X, context 0x%08X, flags 0x%X; 4J thread function 0x%08X)", n, start, startup, context, flags, start == 0x82A26CB8 && context ? load32(context + 8) : 0);
        }
    }
    auto t = std::make_shared<Thread>();
    setupThread(t->guest, stackSize ? stackSize : 0x40000);
    t->suspended = flags & 1;
    t->guestObject = t->guest.kthread;
    store8(t->guest.kthread, 6);                                    // dispatcher type: thread
    { std::lock_guard g(tableLock); guestObjects[t->guest.kthread] = t; }
    uint32_t h = newHandle(t);
    if (handlePtr) store32(handlePtr, h);
    if (idPtr) store32(idPtr, t->guest.id);
    startHostThread([t, startup, start, context] {
        t_self = t;
        setCurrentThread(&t->guest);
        { std::unique_lock l(waitLock); waitCv.wait(l, [&] { return !t->suspended; }); }
        PPCContext& c = t->guest.ctx;
        try {
            if (startup) { c.r3.u64 = start; c.r4.u64 = context; call(c, startup); }
            else { c.r3.u64 = context; call(c, start); }
        } catch (ThreadExit&) {}
        // the KTHREAD records the end as the console kernel does: signal state (+4) and exit
        // status (+0x140), which GetExitCodeThread reads directly
        store32(t->guest.kthread + 0x140, c.r3.u32);
        store32(t->guest.kthread + 4, 1);
        uint32_t code = c.r3.u32;
        releaseThreadMemory(t->guest);
        modify([&] { t->finished = true; t->exitCode = code; });
    }, false);
    ctx.r3.u64 = STATUS_SUCCESS;
}

MCX_IMPORT(ExTerminateThread) { if (t_self) t_self->guest.ctx.r3.u64 = ctx.r3.u64; throw ThreadExit{}; }

// NtResumeThread(handle, previousSuspendCount*)
MCX_IMPORT(NtResumeThread) {
    auto t = std::dynamic_pointer_cast<Thread>(byHandle(ctx.r3.u32));
    if (!t) { ctx.r3.u64 = STATUS_INVALID_HANDLE; return; }
    if (ctx.r4.u32) store32(ctx.r4.u32, t->suspended);
    modify([&] { t->suspended = false; });
    ctx.r3.u64 = STATUS_SUCCESS;
}

MCX_IMPORT(NtYieldExecution) { std::this_thread::yield(); ctx.r3.u64 = STATUS_SUCCESS; }

// KeDelayExecutionThread(mode, alertable, interval*)
MCX_IMPORT(KeDelayExecutionThread) {
    auto until = deadline(ctx.r5.u32);
    if (until <= Clock::now()) std::this_thread::yield(); else std::this_thread::sleep_until(until);
    ctx.r3.u64 = STATUS_SUCCESS;
}

MCX_IMPORT(KeQueryBasePriorityThread) { ctx.r3.u64 = 0; }
MCX_IMPORT(KeSetBasePriorityThread) { ctx.r3.u64 = 0; }
MCX_IMPORT(KeSetAffinityThread) { ctx.r3.u64 = 0; }
MCX_IMPORT(KeEnterCriticalRegion) {}
MCX_IMPORT(KeLeaveCriticalRegion) {}
MCX_IMPORT(KeLockL2) { ctx.r3.u64 = STATUS_SUCCESS; }
MCX_IMPORT(KeUnlockL2) {}
MCX_IMPORT(KeSetCurrentProcessType) {}
MCX_IMPORT(KiApcNormalRoutineNop) {}
MCX_IMPORT(ExRegisterTitleTerminateNotification) {}

// ---- spin locks: a guest word, nonzero while held ----
namespace {
void spinAcquire(uint32_t lock) {
    uint32_t me = __builtin_bswap32(selfId() ? selfId() : 1), expected = 0;
    while (!__atomic_compare_exchange_n(ptr<uint32_t>(lock), &expected, me, false, __ATOMIC_ACQUIRE, __ATOMIC_RELAXED)) {
        expected = 0; std::this_thread::yield();
    }
}
void spinRelease(uint32_t lock) { __atomic_store_n(ptr<uint32_t>(lock), 0u, __ATOMIC_RELEASE); }
}
MCX_IMPORT(KfAcquireSpinLock) { spinAcquire(ctx.r3.u32); ctx.r3.u64 = 0; }      // returns old IRQL
MCX_IMPORT(KfReleaseSpinLock) { spinRelease(ctx.r3.u32); }
MCX_IMPORT(KeAcquireSpinLockAtRaisedIrql) { spinAcquire(ctx.r3.u32); }
MCX_IMPORT(KeReleaseSpinLockFromRaisedIrql) { spinRelease(ctx.r3.u32); }

// ---- DPCs: run the routine at once on the calling thread ----
// KeInitializeDpc(dpc*, routine, context): routine at +0x10, context at +0x14
MCX_IMPORT(KeInitializeDpc) { uint32_t d = ctx.r3.u32; store32(d + 0x10, ctx.r4.u32); store32(d + 0x14, ctx.r5.u32); }
// KeInsertQueueDpc(dpc*, arg1, arg2) -> routine(dpc, context, arg1, arg2)
MCX_IMPORT(KeInsertQueueDpc) {
    uint32_t d = ctx.r3.u32, a1 = ctx.r4.u32, a2 = ctx.r5.u32;
    PPCContext c = ctx;
    c.r3.u64 = d; c.r4.u64 = load32(d + 0x14); c.r5.u64 = a1; c.r6.u64 = a2;
    call(c, load32(d + 0x10));
    ctx.r3.u64 = 1;
}

// ---- events, semaphores, mutants, timers by handle ----
// NtCreateEvent(handle*, objectAttributes, type (0 notification, 1 synchronization), initialState)
MCX_IMPORT(NtCreateEvent) { store32(ctx.r3.u32, newHandle(std::make_shared<Event>(ctx.r5.u32 == 0, ctx.r6.u32 != 0))); ctx.r3.u64 = STATUS_SUCCESS; }
// NtSetEvent(handle, previousState*) / NtClearEvent(handle)
MCX_IMPORT(NtSetEvent) {
    auto e = std::dynamic_pointer_cast<Event>(byHandle(ctx.r3.u32));
    if (!e) { ctx.r3.u64 = STATUS_INVALID_HANDLE; return; }
    uint32_t prevPtr = ctx.r4.u32;
    modify([&] { if (prevPtr) store32(prevPtr, e->state); e->state = true; });
    ctx.r3.u64 = STATUS_SUCCESS;
}
MCX_IMPORT(NtClearEvent) {
    auto e = std::dynamic_pointer_cast<Event>(byHandle(ctx.r3.u32));
    if (e) modify([&] { e->state = false; });
    ctx.r3.u64 = e ? STATUS_SUCCESS : STATUS_INVALID_HANDLE;
}
// NtCreateSemaphore(handle*, objectAttributes, initialCount, maximumCount)
MCX_IMPORT(NtCreateSemaphore) { store32(ctx.r3.u32, newHandle(std::make_shared<Semaphore>(int32_t(ctx.r5.u32), int32_t(ctx.r6.u32)))); ctx.r3.u64 = STATUS_SUCCESS; }
// NtReleaseSemaphore(handle, releaseCount, previousCount*)
MCX_IMPORT(NtReleaseSemaphore) {
    auto s = std::dynamic_pointer_cast<Semaphore>(byHandle(ctx.r3.u32));
    if (!s) { ctx.r3.u64 = STATUS_INVALID_HANDLE; return; }
    int32_t n = int32_t(ctx.r4.u32); uint32_t prevPtr = ctx.r5.u32;
    modify([&] { if (prevPtr) store32(prevPtr, s->count); s->count = std::min(s->count + n, s->limit); });
    ctx.r3.u64 = STATUS_SUCCESS;
}
// NtCreateMutant(handle*, objectAttributes, initialOwner)
MCX_IMPORT(NtCreateMutant) {
    auto m = std::make_shared<Mutant>();
    if (ctx.r5.u32) { m->owner = selfId(); m->recursion = 1; }
    store32(ctx.r3.u32, newHandle(m)); ctx.r3.u64 = STATUS_SUCCESS;
}
// NtReleaseMutant(handle, previousCount*)
MCX_IMPORT(NtReleaseMutant) {
    auto m = std::dynamic_pointer_cast<Mutant>(byHandle(ctx.r3.u32));
    if (!m) { ctx.r3.u64 = STATUS_INVALID_HANDLE; return; }
    modify([&] { if (m->recursion && --m->recursion == 0) m->owner = 0; });
    ctx.r3.u64 = STATUS_SUCCESS;
}
// NtCreateTimer(handle*, objectAttributes, type (0 notification, 1 synchronization))
MCX_IMPORT(NtCreateTimer) { store32(ctx.r3.u32, newHandle(std::make_shared<Timer>(ctx.r5.u32 == 0))); ctx.r3.u64 = STATUS_SUCCESS; }
// NtSetTimerEx(handle, dueTime*, apcRoutine, apcMode, apcContext, resume, period (ms), previousState*)
MCX_IMPORT(NtSetTimerEx) {
    auto t = std::dynamic_pointer_cast<Timer>(byHandle(ctx.r3.u32));
    if (!t) { ctx.r3.u64 = STATUS_INVALID_HANDLE; return; }
    auto due = deadline(ctx.r4.u32);
    int32_t periodMs = int32_t(ctx.r9.u32);
    if (ctx.r5.u32) log("NtSetTimerEx with an APC routine: APCs are not delivered");
    modify([&] { t->state = false; t->due = due; t->period = std::chrono::milliseconds(periodMs > 0 ? periodMs : 0); });
    ctx.r3.u64 = STATUS_SUCCESS;
}
MCX_IMPORT(NtCancelTimer) {
    auto t = std::dynamic_pointer_cast<Timer>(byHandle(ctx.r3.u32));
    if (t) modify([&] { t->due = Clock::time_point::max(); });
    ctx.r3.u64 = t ? STATUS_SUCCESS : STATUS_INVALID_HANDLE;
}

// ---- waits ----
// NtWaitForSingleObjectEx(handle, waitMode, alertable, timeout*)
MCX_IMPORT(NtWaitForSingleObjectEx) { ctx.r3.u64 = wait({byHandle(ctx.r3.u32)}, false, deadline(ctx.r6.u32)); }
// NtWaitForMultipleObjectsEx(count, handles*, waitType (0 all, 1 any), waitMode, alertable, timeout*)
MCX_IMPORT(NtWaitForMultipleObjectsEx) {
    std::vector<std::shared_ptr<Object>> objs;
    for (uint32_t i = 0; i < ctx.r3.u32; i++) objs.push_back(byHandle(load32(ctx.r4.u32 + i * 4)));
    ctx.r3.u64 = wait(objs, ctx.r5.u32 == 0, deadline(ctx.r8.u32));
}
// KeWaitForSingleObject(object*, reason, mode, alertable, timeout*)
MCX_IMPORT(KeWaitForSingleObject) { ctx.r3.u64 = wait({byGuestObject(ctx.r3.u32)}, false, deadline(ctx.r7.u32)); }
// KeWaitForMultipleObjects(count, objects*, waitType, reason, mode, alertable, timeout*, waitBlocks)
MCX_IMPORT(KeWaitForMultipleObjects) {
    std::vector<std::shared_ptr<Object>> objs;
    for (uint32_t i = 0; i < ctx.r3.u32; i++) objs.push_back(byGuestObject(load32(ctx.r4.u32 + i * 4)));
    ctx.r3.u64 = wait(objs, ctx.r5.u32 == 0, deadline(ctx.r9.u32));
}
// KeSetEvent(event*, increment, wait) -> previous state; KeResetEvent(event*) -> previous state
MCX_IMPORT(KeSetEvent) {
    auto e = std::dynamic_pointer_cast<Event>(byGuestObject(ctx.r3.u32));
    uint32_t prev = 0;
    if (e) modify([&] { prev = e->state; e->state = true; });
    store32(ctx.r3.u32 + 4, 1);
    ctx.r3.u64 = prev;
}
MCX_IMPORT(KeResetEvent) {
    auto e = std::dynamic_pointer_cast<Event>(byGuestObject(ctx.r3.u32));
    uint32_t prev = 0;
    if (e) modify([&] { prev = e->state; e->state = false; });
    store32(ctx.r3.u32 + 4, 0);
    ctx.r3.u64 = prev;
}

// ---- handles ----
MCX_IMPORT(NtClose) {
    std::lock_guard g(tableLock);
    auto it = handles.find(ctx.r3.u32);
    if (it == handles.end()) { ctx.r3.u64 = STATUS_INVALID_HANDLE; return; }
    auto object = it->second;
    handles.erase(it);
    // a finished thread whose last handle closes: drop it and its KTHREAD (thread-heavy code,
    // such as the sound stream retries, creates thousands)
    if (auto t = std::dynamic_pointer_cast<Thread>(object)) {
        bool open = false;
        for (auto& [h, o] : handles) if (o == object) { open = true; break; }
        if (!open && t->finished && t->guest.kthread) {
            guestObjects.erase(t->guest.kthread);
            free(t->guest.kthread);
            t->guest.kthread = 0;
        }
    }
    ctx.r3.u64 = STATUS_SUCCESS;
}
// NtDuplicateObject(handle, newHandle*, options)
MCX_IMPORT(NtDuplicateObject) {
    auto o = byHandle(ctx.r3.u32);
    if (!o) { ctx.r3.u64 = STATUS_INVALID_HANDLE; return; }
    store32(ctx.r4.u32, newHandle(o));
    ctx.r3.u64 = STATUS_SUCCESS;
}
// ObReferenceObjectByHandle(handle, objectType, object*): threads give their KTHREAD; other
// objects get a guest dispatcher block mapped back to them
MCX_IMPORT(ObReferenceObjectByHandle) {
    auto o = byHandle(ctx.r3.u32);
    if (!o) { ctx.r3.u64 = STATUS_INVALID_HANDLE; return; }
    if (!o->guestObject) {
        uint32_t g = alloc(0x40);
        std::lock_guard l(tableLock);
        o->guestObject = g; guestObjects[g] = o;
    }
    store32(ctx.r5.u32, o->guestObject);
    ctx.r3.u64 = STATUS_SUCCESS;
}
MCX_IMPORT(ObDereferenceObject) {}
