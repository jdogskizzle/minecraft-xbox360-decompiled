// Kernel objects shared between the kernel imports: the handle table, the wait lock and the
// object base class (see kernel_objects.cpp).
#pragma once
#include "guest.h"
#include <chrono>
#include <condition_variable>
#include <memory>
#include <mutex>

namespace mcx {

using Clock = std::chrono::steady_clock;

constexpr uint32_t STATUS_TIMEOUT = 0x102, STATUS_INVALID_HANDLE = 0xC0000008, STATUS_ABANDONED = 0x80;
constexpr uint32_t CURRENT_THREAD = 0xFFFFFFFE;


struct Object {
    virtual ~Object() = default;
    virtual bool signalled(uint32_t threadId) = 0;      // under waitLock
    virtual void acquire(uint32_t threadId) {}          // consume a signal (auto-reset etc.)
    virtual Clock::time_point wakeAt() { return Clock::time_point::max(); }
    uint32_t guestObject = 0;                           // ObReferenceObjectByHandle result
};

struct Event : Object {
    bool manual, state;
    Event(bool manual, bool state) : manual(manual), state(state) {}
    bool signalled(uint32_t) override { return state; }
    void acquire(uint32_t) override { if (!manual) state = false; }
};

extern std::mutex waitLock;                 // guards every object's state
extern std::condition_variable waitCv;

uint32_t newHandle(std::shared_ptr<Object> o);
std::shared_ptr<Object> byHandle(uint32_t h);
template <class T> std::shared_ptr<T> handleAs(uint32_t h) { return std::dynamic_pointer_cast<T>(byHandle(h)); }
// change object state under the wait lock, then wake waiters
template <class F> void modify(F f) { { std::lock_guard l(waitLock); f(); } waitCv.notify_all(); }

// Completes an XOVERLAPPED request at once (result, length, extended error, event). Returns what
// the XAM call returns: ERROR_IO_PENDING with an overlapped, else the result itself.
inline uint32_t completeOverlapped(uint32_t overlapped, uint32_t result, uint32_t length = 0) {
    constexpr uint32_t ERROR_IO_PENDING = 997;
    if (!overlapped) return result;
    store32(overlapped, result); store32(overlapped + 4, length);
    store32(overlapped + 0x18, result ? 0x80070000u | result : 0);
    if (uint32_t h = load32(overlapped + 0xC)) if (auto e = handleAs<Event>(h)) modify([&] { e->state = true; });
    return ERROR_IO_PENDING;
}

} // namespace mcx
