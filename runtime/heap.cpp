// The game's heap functions (an NT-style heap library linked into the title, under malloc,
// operator new and XMemAlloc) replaced by the runtime's allocator, as recompilation projects
// usually do: the original grows and trims itself through virtual memory reserve/commit/
// decommit calls whose exact semantics it depends on. Every heap handle shares one allocator.
// TU75 addresses; blocks are 16-byte aligned and zeroed.
#include "guest.h"
#include <algorithm>
#include <cstring>

using namespace mcx;

// RtlAllocateHeap(heap, flags, size) -> block
MCX_HOOK(82B62B50) { ctx.r3.u64 = heapAlloc(ctx.r5.u32); }

// RtlFreeHeap(heap, flags, block) -> TRUE
MCX_HOOK(82B63448) { if (ctx.r5.u32) heapFree(ctx.r5.u32); ctx.r3.u64 = 1; }

// RtlSizeHeap(heap, flags, block) -> size (rounded up to 16 bytes)
MCX_HOOK(82B61DC8) { ctx.r3.u64 = heapSize(ctx.r5.u32); }

// RtlReAllocateHeap(heap, flags, block, size) -> block; HEAP_REALLOC_IN_PLACE_ONLY (0x10)
// fails unless the block is already big enough
MCX_HOOK(82B63740) {
    uint32_t flags = ctx.r4.u32, old = ctx.r5.u32, size = ctx.r6.u32, oldSize = old ? heapSize(old) : 0;
    if (old && size <= oldSize) { ctx.r3.u64 = old; return; }
    if (flags & 0x10) { ctx.r3.u64 = 0; return; }
    uint32_t a = heapAlloc(size);
    if (old) { std::memcpy(ptr(a), ptr(old), std::min(oldSize, size)); heapFree(old); }
    ctx.r3.u64 = a;
}
