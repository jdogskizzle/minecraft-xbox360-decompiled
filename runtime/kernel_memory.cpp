// Kernel/XAM memory imports, on the guest heaps (memory.cpp).
#include "guest.h"

using namespace mcx;

namespace {
constexpr uint32_t MEM_COMMIT = 0x1000, MEM_RELEASE = 0x8000, MEM_PRIVATE = 0x20000,
                   MEM_LARGE_PAGES = 0x20000000, PAGE_READWRITE = 0x04;
}

// NtAllocateVirtualMemory(base*, size*, allocationType, protect, debugMemory)
MCX_IMPORT(NtAllocateVirtualMemory) {
    uint32_t basePtr = ctx.r3.u32, sizePtr = ctx.r4.u32, type = ctx.r5.u32;
    uint32_t want = load32(basePtr), size = load32(sizePtr), b, s;
    if (want && allocContaining(want, b, s)) { ctx.r3.u64 = STATUS_SUCCESS; return; }   // commit of a reservation
    uint32_t align = type & MEM_LARGE_PAGES ? 0x10000 : 0x1000;
    size = (size + align - 1) & ~(align - 1);
    uint32_t a = alloc(size, 0x10000);
    store32(basePtr, a); store32(sizePtr, size);
    ctx.r3.u64 = STATUS_SUCCESS;
}

// NtFreeVirtualMemory(base*, size*, freeType, debugMemory)
MCX_IMPORT(NtFreeVirtualMemory) {
    if (ctx.r5.u32 & MEM_RELEASE) free(load32(ctx.r3.u32));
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
