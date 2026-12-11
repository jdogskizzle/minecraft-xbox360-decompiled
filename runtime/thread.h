// Guest threads: each runs recompiled code on a host thread with its own PPCContext and the
// kernel structures the game reads through r13 (processor control region, current thread).
#pragma once
#include "guest.h"
#include <functional>

namespace mcx {

struct GuestThread {
    uint32_t id = 0;
    uint32_t pcr = 0, kthread = 0, tls = 0, stack = 0, stackSize = 0;
    PPCContext ctx{};
};

// Allocates the thread's guest structures and stack and prepares ctx (r1, r13).
void setupThread(GuestThread& t, uint32_t stackSize);
// Frees a finished thread's stack, TLS and processor block (its KTHREAD stays, for exit status).
void releaseThreadMemory(GuestThread& t);
// Runs fn on a new host thread with a large host stack (recompiled code is stack-hungry).
void startHostThread(std::function<void()> fn, bool join);
GuestThread* currentThread();
// Prints each guest thread's last call return address (lr) and stack pointer.
void dumpThreads();
void setCurrentThread(GuestThread* t);

} // namespace mcx
