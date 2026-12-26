// Shared helpers for the PC runtime: guest memory access, allocation and calls into
// recompiled code. Guest addresses are 32-bit offsets into one 4 GB host mapping (g_base);
// guest data is big-endian.
#pragma once
#include <ppc_recomp_shared.h>
#include <cstdint>
#include <cstdio>
#include <string>

namespace mcx {

extern uint8_t* g_base;

template <class T = uint8_t> inline T* ptr(uint32_t a) { return reinterpret_cast<T*>(g_base + a); }
inline uint32_t addr(const void* p) { return uint32_t(static_cast<const uint8_t*>(p) - g_base); }

inline uint8_t load8(uint32_t a) { return *ptr(a); }
inline uint16_t load16(uint32_t a) { return __builtin_bswap16(*ptr<uint16_t>(a)); }
inline uint32_t load32(uint32_t a) { return __builtin_bswap32(*ptr<uint32_t>(a)); }
inline uint64_t load64(uint32_t a) { return __builtin_bswap64(*ptr<uint64_t>(a)); }
inline void store8(uint32_t a, uint8_t v) { *ptr(a) = v; }
inline void store16(uint32_t a, uint16_t v) { *ptr<uint16_t>(a) = __builtin_bswap16(v); }
inline void store32(uint32_t a, uint32_t v) { *ptr<uint32_t>(a) = __builtin_bswap32(v); }
inline void store64(uint32_t a, uint64_t v) { *ptr<uint64_t>(a) = __builtin_bswap64(v); }

// Guest heaps: "virtual" for ordinary allocations, "physical" for memory the game hands to
// the GPU or audio hardware (MmAllocatePhysicalMemory). Returned blocks are zeroed.
void memoryInit();
void openBeyondEnd();                             // for the harness: zeros after the last address
void clearEndsOfMemory();
void protectFunctionTable();                         // a write to the table of functions faults from here on
bool inFunctionTable(uint32_t address);
void separatePhysicalMemory();                    // for the harness: copies of the process stop sharing physical memory
uint32_t alloc(uint32_t size, uint32_t align = 16, bool physical = false);
void free(uint32_t a);
uint32_t allocSize(uint32_t a);
// The game's heaps (heap.cpp replaces its heap functions): a separate region, zeroed blocks.
uint32_t heapAlloc(uint32_t size);
void heapFree(uint32_t a);
uint32_t heapSize(uint32_t a);
// The heap block containing guest address a (linear scan: for queries, not hot paths).
bool allocContaining(uint32_t a, uint32_t& base, uint32_t& size);
bool gameHeapContaining(uint32_t a, uint32_t& base, uint32_t& size);   // the same, for the game's own heap

// NTSTATUS / Win32 codes the imports return
constexpr uint32_t STATUS_SUCCESS = 0, STATUS_UNSUCCESSFUL = 0xC0000001, STATUS_NO_MEMORY = 0xC0000017,
                   STATUS_OBJECT_NAME_NOT_FOUND = 0xC0000034, STATUS_NOT_IMPLEMENTED = 0xC0000002;

// A resource section of the executable (XexGetModuleSection), e.g. "media".
bool moduleResource(const char* name, uint32_t& address, uint32_t& size);

// Guest path -> host path of an existing game file (fs.cpp).
bool resolveGamePath(const std::string& guest, std::string& host);
// Makes "name:" in guest paths refer to a host directory (an empty directory unmounts it).
void mountPath(const std::string& name, const std::string& hostDir);

// Call a guest function by address (through the recompiled function table).
void call(PPCContext& ctx, uint32_t guestFunction);

namespace harness {
// While the test harness runs a function, a fault there jumps back to it instead of ending the program.
extern thread_local struct __jmp_buf_tag* guard;
extern thread_local uint32_t faultAddress;   // where the last guarded fault happened (guest address, or 0)
extern thread_local bool faultWasNull;           // whether it was through a null pointer of the host
extern thread_local bool faultWasDivision;       // or a division by zero
extern bool nullPageClosed;                      // page 0 of the game's memory is inaccessible just now
extern thread_local char fatalText[200];       // what fatal() said, when that is what ended the guarded run
int runAll();
void unknownCall(PPCContext& ctx, uint32_t target);   // a call to something that is not a function (the test harness answers it)
bool demandPage(uint32_t guestAddress);                // gives the harness's fault handler a zero page to read and write
void start();      // MCX_HARNESS: run on a thread of its own once the game has set up its entity data
}

[[noreturn]] void fatal(const char* fmt, ...) __attribute__((format(printf, 1, 2)));
void log(const char* fmt, ...) __attribute__((format(printf, 1, 2)));

} // namespace mcx

// Replaces a recompiled game function: the generated sub_XXXXXXXX are weak aliases, and both
// direct calls and the indirect-call table resolve through them, so a definition here takes
// over every call. Use for the graphics layer (Direct3D) and other subsystems reimplemented on
// the PC. The original stays callable as __imp__sub_XXXXXXXX.
#define MCX_HOOK(address) PPC_FUNC(sub_##address)
// Declares the original of a hooked function, to call it from the hook.
#define MCX_ORIGINAL(address) extern "C" PPC_FUNC(__imp__sub_##address)
// The game's behaviour of a function that the runtime replaces: its rewrite where there is one (MCX_OVERRIDE_BEHIND), else its machine code.
#define MCX_REWRITTEN(address) extern __attribute__((weak)) PPC_FUNC(rewritten_##address)
#define MCX_GAME_CODE(address, ctx, base) (rewritten_##address ? rewritten_##address(ctx, base) : __imp__sub_##address(ctx, base))

// Defines the implementation of a kernel/XAM import (overriding the generated weak stub).
// Arguments arrive in ctx.r3..r10; the result goes in ctx.r3.
#define MCX_IMPORT(name) PPC_FUNC(__imp__##name)
