// Kernel/XAM memory imports, on the guest heaps (memory.cpp).
#include "guest.h"
#include <cstdlib>
#include <cstring>

using namespace mcx;

namespace {
// MCX_TRACE_MEM=1: log virtual memory allocations and frees
bool traceMem() { static const bool on = getenv("MCX_TRACE_MEM") != nullptr; return on; }
constexpr uint32_t MEM_COMMIT = 0x1000, MEM_RESERVE = 0x2000, MEM_DECOMMIT = 0x4000, MEM_RELEASE = 0x8000, MEM_PRIVATE = 0x20000,
                   MEM_LARGE_PAGES = 0x20000000, PAGE_READWRITE = 0x04, STATUS_MEMORY_NOT_ALLOCATED = 0xC00000A0;
}

// NtAllocateVirtualMemory(base*, size*, allocationType, protect, debugMemory)
MCX_IMPORT(NtAllocateVirtualMemory) {
    uint32_t basePtr = ctx.r3.u32, sizePtr = ctx.r4.u32, type = ctx.r5.u32;
    uint32_t want = load32(basePtr), size = load32(sizePtr), b, s;
    // committing pages of an earlier reservation: already backed. A reservation (MEM_RESERVE)
    // always gets new memory: its requested base can be anything (the game's heap passes an
    // uninitialised one), so it must never be taken to mean an existing region.
    if (!(type & MEM_RESERVE) && want && allocContaining(want, b, s)) {
        if (traceMem()) log("NtAllocateVirtualMemory(base 0x%08X, size 0x%X, type 0x%X): commit inside 0x%08X+0x%X", want, size, type, b, s);
        ctx.r3.u64 = STATUS_SUCCESS; return;
    }
    uint32_t align = type & MEM_LARGE_PAGES ? 0x10000 : 0x1000;
    size = (size + align - 1) & ~(align - 1);
    uint32_t a = alloc(size, 0x10000);
    store32(basePtr, a); store32(sizePtr, size);
    if (traceMem()) log("NtAllocateVirtualMemory(base 0x%08X, size 0x%X, type 0x%X) -> 0x%08X+0x%X", want, load32(sizePtr), type, a, size);
    ctx.r3.u64 = STATUS_SUCCESS;
}

// NtFreeVirtualMemory(base*, size*, freeType, debugMemory)
MCX_IMPORT(NtFreeVirtualMemory) {
    if (traceMem()) log("NtFreeVirtualMemory(base 0x%08X, size 0x%X, type 0x%X)", load32(ctx.r3.u32), load32(ctx.r4.u32), ctx.r5.u32);
    uint32_t region = load32(ctx.r3.u32), size = load32(ctx.r4.u32);
    if (!region) { ctx.r3.u64 = STATUS_MEMORY_NOT_ALLOCATED; return; }          // nothing lives there; decommitting would clear other memory
    if (ctx.r5.u32 & MEM_RELEASE) free(region);
    // decommitted pages read as zero when committed again (heaps rely on it)
    else if (ctx.r5.u32 & MEM_DECOMMIT) std::memset(ptr(region & ~0xFFFu), 0, ((region & 0xFFFu) + size + 0xFFF) & ~0xFFFu);
    ctx.r3.u64 = STATUS_SUCCESS;
}

// NtQueryVirtualMemory(address, MEMORY_BASIC_INFORMATION*)
MCX_IMPORT(NtQueryVirtualMemory) {
    uint32_t a = ctx.r3.u32, info = ctx.r4.u32, b, s;
    if (!allocContaining(a, b, s)) { b = a & ~0xFFFu; s = 0x1000; }
    store32(info + 0x00, b); store32(info + 0x04, b); store32(info + 0x08, PAGE_READWRITE);
    store32(info + 0x0C, s - (a & ~0xFFFu) + b); store32(info + 0x10, MEM_COMMIT);
    store32(info + 0x14, PAGE_READWRITE); store32(info + 0x18, MEM_PRIVATE);
    ctx.r3.u64 = STATUS_SUCCESS;
}

// MmAllocatePhysicalMemoryEx(flags, size, protect, minAddress, maxAddress, alignment) -> address
MCX_IMPORT(MmAllocatePhysicalMemoryEx) {
    uint32_t align = ctx.r8.u32 < 0x1000 ? 0x1000 : ctx.r8.u32;
    ctx.r3.u64 = alloc(ctx.r4.u32, align, true);
}
MCX_IMPORT(MmFreePhysicalMemory) { free(ctx.r4.u32); }                      // (type, address)
MCX_IMPORT(MmGetPhysicalAddress) { ctx.r3.u64 = ctx.r3.u32 & 0x1FFFFFFF; }
MCX_IMPORT(MmQueryAddressProtect) { ctx.r3.u64 = PAGE_READWRITE; }
MCX_IMPORT(MmQueryAllocationSize) { ctx.r3.u64 = allocSize(ctx.r3.u32); }

// ExAllocatePoolTypeWithTag(size, tag, type) -> address
MCX_IMPORT(ExAllocatePoolTypeWithTag) { ctx.r3.u64 = alloc(ctx.r3.u32); }
MCX_IMPORT(ExFreePool) { free(ctx.r3.u32); }

// XamAlloc(flags, size, address*) -> HRESULT
MCX_IMPORT(XamAlloc) { store32(ctx.r5.u32, alloc(ctx.r4.u32)); ctx.r3.u64 = 0; }
MCX_IMPORT(XamFree) { free(ctx.r3.u32); ctx.r3.u64 = 0; }
