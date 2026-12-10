// MCX_SELFTEST=1: before starting the title, check recompiled library routines against host
// references over many sizes, alignments and overlaps (guest memcpy at 0x82B8E8B0 and memset at
// 0x82B8FD20 in TU75; memcpy, so non-overlapping copies only). A mismatch points at a recompilation bug.
#include "guest.h"
#include "thread.h"
#include <cstring>
#include <random>
#include <vector>

namespace mcx {

namespace { constexpr uint32_t GUEST_MEMCPY = 0x82B8E8B0, GUEST_MEMSET = 0x82B8FD20; }

int selfTest() {
    GuestThread t;
    setupThread(t, 0x10000);
    setCurrentThread(&t);
    uint32_t buf = alloc(0x4000, 0x100);
    std::mt19937 rng(1);
    std::vector<uint8_t> expect(0x4000);
    int failures = 0, cases = 0;
    auto check = [&](const char* what, uint32_t dst, uint32_t src, uint32_t n) {
        if (std::memcmp(ptr(buf), expect.data(), expect.size()) == 0) return;
        if (failures++ < 10) {
            size_t i = 0; while (ptr(buf)[i] == expect[i]) i++;
            log("selftest %s(dst +%u, src +%u, n %u): first difference at +%zu (got 0x%02X, want 0x%02X)",
                what, dst - buf, src - buf, n, i, ptr(buf)[i], expect[i]);
        }
    };
    for (uint32_t n : {0u, 1u, 2u, 3u, 4u, 5u, 7u, 8u, 15u, 16u, 17u, 31u, 32u, 33u, 63u, 64u, 87u, 127u, 128u, 129u, 255u, 256u, 300u, 1000u, 4096u, 5000u}) {
        for (uint32_t da = 0; da < 8; da++) for (uint32_t sa = 0; sa < 8; sa++) for (int overlap = 0; overlap <= 0; overlap++) {
            for (auto& b : expect) b = uint8_t(rng());
            std::memcpy(ptr(buf), expect.data(), expect.size());
            uint32_t src = buf + 0x100 + sa, dst = overlap == 0 ? buf + 0x2000 + da : src + overlap * int32_t(n / 2 + 1) + da;
            std::memmove(expect.data() + (dst - buf), expect.data() + (src - buf), n);
            t.ctx.r3.u64 = dst; t.ctx.r4.u64 = src; t.ctx.r5.u64 = n;
            call(t.ctx, GUEST_MEMCPY);
            cases++;
            check("memcpy", dst, src, n);
        }
        for (uint32_t da = 0; da < 8; da++) {
            for (auto& b : expect) b = uint8_t(rng());
            std::memcpy(ptr(buf), expect.data(), expect.size());
            uint32_t dst = buf + 0x100 + da; uint8_t v = uint8_t(rng());
            std::memset(expect.data() + (dst - buf), v, n);
            t.ctx.r3.u64 = dst; t.ctx.r4.u64 = v; t.ctx.r5.u64 = n;
            call(t.ctx, GUEST_MEMSET);
            cases++;
            check("memset", dst, 0, n);
        }
    }
    log("selftest: %d cases, %d failures", cases, failures);
    return failures ? 1 : 0;
}

} // namespace mcx
