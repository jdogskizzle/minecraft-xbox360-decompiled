// Runtime-library, time and process imports.
#include "guest.h"
#include <chrono>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <string>
#include <strings.h>

using namespace mcx;

namespace {
std::string guestString(uint32_t a) { return a ? std::string(ptr<char>(a)) : std::string(); }
// FILETIME: 100 ns units since 1601-01-01
uint64_t fileTimeNow() {
    using namespace std::chrono;
    return uint64_t(duration_cast<nanoseconds>(system_clock::now().time_since_epoch()).count() / 100) + 116444736000000000ull;
}
} // namespace

// ---- time: the console's timebase and performance counter tick at 50 MHz ----
uint64_t PPCQueryTimebase() {
    static const auto start = std::chrono::steady_clock::now();
    auto ns = std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now() - start).count();
    return uint64_t(ns) / 20;
}
MCX_IMPORT(KeQueryPerformanceFrequency) { ctx.r3.u64 = 50000000; }
MCX_IMPORT(KeQuerySystemTime) { store64(ctx.r3.u32, fileTimeNow()); }
MCX_IMPORT(NtQuerySystemTime) { store64(ctx.r3.u32, fileTimeNow()); ctx.r3.u64 = STATUS_SUCCESS; }

// RtlTimeToTimeFields(time*, TIME_FIELDS*)
MCX_IMPORT(RtlTimeToTimeFields) {
    uint64_t t = load64(ctx.r3.u32);
    time_t secs = time_t(t / 10000000ull - 11644473600ull);
    std::tm tm{}; gmtime_r(&secs, &tm);
    uint32_t f = ctx.r4.u32;
    store16(f + 0, tm.tm_year + 1900); store16(f + 2, tm.tm_mon + 1); store16(f + 4, tm.tm_mday);
    store16(f + 6, tm.tm_hour); store16(f + 8, tm.tm_min); store16(f + 10, tm.tm_sec);
    store16(f + 12, uint16_t(t / 10000 % 1000)); store16(f + 14, tm.tm_wday);
}

// ---- strings: ANSI_STRING / UNICODE_STRING = { u16 length, u16 maximumLength, u32 buffer } ----
MCX_IMPORT(RtlInitAnsiString) {
    uint32_t s = ctx.r3.u32, src = ctx.r4.u32;
    uint16_t len = src ? uint16_t(std::strlen(ptr<char>(src))) : 0;
    store16(s, len); store16(s + 2, src ? len + 1 : 0); store32(s + 4, src);
}
MCX_IMPORT(RtlInitUnicodeString) {
    uint32_t s = ctx.r3.u32, src = ctx.r4.u32;
    uint16_t n = 0;
    if (src) while (load16(src + n * 2)) n++;
    store16(s, n * 2); store16(s + 2, src ? n * 2 + 2 : 0); store32(s + 4, src);
}
// RtlUnicodeStringToAnsiString(ansi*, unicode*, allocate)
MCX_IMPORT(RtlUnicodeStringToAnsiString) {
    uint32_t dst = ctx.r3.u32, src = ctx.r4.u32;
    uint16_t chars = load16(src) / 2;
    uint32_t in = load32(src + 4), buf;
    if (ctx.r5.u32) { buf = alloc(chars + 1); store16(dst + 2, chars + 1); store32(dst + 4, buf); }
    else { buf = load32(dst + 4); if (load16(dst + 2) < chars + 1) { ctx.r3.u64 = 0x80000005; return; } }
    for (uint16_t i = 0; i < chars; i++) { uint16_t c = load16(in + i * 2); store8(buf + i, c < 0x100 ? uint8_t(c) : '?'); }
    store8(buf + chars, 0); store16(dst, chars);
    ctx.r3.u64 = STATUS_SUCCESS;
}
MCX_IMPORT(RtlFreeAnsiString) { uint32_t s = ctx.r3.u32; if (load32(s + 4)) free(load32(s + 4)); store32(s + 4, 0); }

// ---- process, debugging, termination ----
MCX_IMPORT(KeGetCurrentProcessType) { ctx.r3.u64 = 1; }                 // title process
MCX_IMPORT(XexCheckExecutablePrivilege) { ctx.r3.u64 = 0; }
MCX_IMPORT(DbgPrint) { std::string s = guestString(ctx.r3.u32); while (!s.empty() && s.back() == '\n') s.pop_back(); log("DbgPrint: %s", s.c_str()); }
MCX_IMPORT(KeBugCheck) { fatal("guest KeBugCheck(0x%08X)", ctx.r3.u32); }
MCX_IMPORT(KeBugCheckEx) { fatal("guest KeBugCheckEx(0x%08X, 0x%08X, 0x%08X, 0x%08X, 0x%08X)", ctx.r3.u32, ctx.r4.u32, ctx.r5.u32, ctx.r6.u32, ctx.r7.u32); }
MCX_IMPORT(HalReturnToFirmware) { fatal("guest HalReturnToFirmware(%u)", ctx.r3.u32); }
MCX_IMPORT(XamLoaderTerminateTitle) { log("title terminated itself (XamLoaderTerminateTitle)"); std::fflush(stderr); std::_Exit(0); }

// Other modules (XexLoadImage): none are available; titles fall back when loading fails.
MCX_IMPORT(XexLoadImage) { log("XexLoadImage(\"%s\") -> not found", guestString(ctx.r3.u32).c_str()); ctx.r3.u64 = STATUS_OBJECT_NAME_NOT_FOUND; }
MCX_IMPORT(XexGetProcedureAddress) { store32(ctx.r5.u32, 0); ctx.r3.u64 = STATUS_UNSUCCESSFUL; }

// The title's own module only. XexGetModuleHandle(name, handle*); XexGetModuleSection(handle,
// name, data*, size*)
namespace { constexpr uint32_t TITLE_MODULE = 0x80000001, STATUS_DLL_NOT_FOUND = 0xC0000135; }
MCX_IMPORT(XexGetModuleHandle) {
    std::string name = guestString(ctx.r3.u32);
    bool self = name.empty() || strcasecmp(name.c_str(), "default.xex") == 0;
    store32(ctx.r4.u32, self ? TITLE_MODULE : 0);
    if (!self) log("XexGetModuleHandle(\"%s\") -> not found", name.c_str());
    ctx.r3.u64 = self ? STATUS_SUCCESS : STATUS_DLL_NOT_FOUND;
}
MCX_IMPORT(XexGetModuleSection) {
    std::string name = guestString(ctx.r4.u32);
    uint32_t a, size;
    bool ok = moduleResource(name.c_str(), a, size);
    if (ok) { store32(ctx.r5.u32, a); store32(ctx.r6.u32, size); }
    else log("XexGetModuleSection(\"%s\") -> not found", name.c_str());
    ctx.r3.u64 = ok ? STATUS_SUCCESS : STATUS_OBJECT_NAME_NOT_FOUND;
}

// Common NTSTATUS -> Win32 error codes
MCX_IMPORT(RtlNtStatusToDosError) {
    switch (ctx.r3.u32) {
    case 0: ctx.r3.u64 = 0; break;
    case 0xC0000034: case 0xC000000F: ctx.r3.u64 = 2; break;      // ERROR_FILE_NOT_FOUND
    case 0xC000003A: ctx.r3.u64 = 3; break;                       // ERROR_PATH_NOT_FOUND
    case 0xC0000022: ctx.r3.u64 = 5; break;                       // ERROR_ACCESS_DENIED
    case 0xC0000008: ctx.r3.u64 = 6; break;                       // ERROR_INVALID_HANDLE
    case 0xC0000017: ctx.r3.u64 = 8; break;                       // ERROR_NOT_ENOUGH_MEMORY
    case 0xC0000011: ctx.r3.u64 = 38; break;                      // ERROR_HANDLE_EOF
    case 0x80000006: ctx.r3.u64 = 18; break;                      // ERROR_NO_MORE_FILES
    case 0xC0000035: ctx.r3.u64 = 183; break;                     // ERROR_ALREADY_EXISTS
    case 0x102: ctx.r3.u64 = 258; break;                          // WAIT_TIMEOUT
    default: ctx.r3.u64 = 317;                                    // ERROR_MR_MID_NOT_FOUND
    }
}

// ExGetXConfigSetting(category, setting, buffer*, size, requiredSize*): console settings.
// English, everything else zero.
MCX_IMPORT(ExGetXConfigSetting) {
    uint16_t category = ctx.r3.u16, setting = ctx.r4.u16;
    uint32_t buffer = ctx.r5.u32, size = ctx.r6.u16, required = ctx.r7.u32;
    if (buffer && size) std::memset(ptr(buffer), 0, size);
    if (category == 3 && setting == 9 && buffer && size >= 4) store32(buffer, 1);   // XCONFIG_USER_LANGUAGE: English
    if (required) store16(required, 4);
    ctx.r3.u64 = STATUS_SUCCESS;
}

// RtlCompareMemoryUlong(source, length, pattern) -> bytes from the start matching the pattern
MCX_IMPORT(RtlCompareMemoryUlong) {
    uint32_t src = ctx.r3.u32, len = ctx.r4.u32 & ~3u, pattern = ctx.r5.u32, n = 0;
    while (n < len && load32(src + n) == pattern) n += 4;
    ctx.r3.u64 = n;
}

// RtlRaiseException(EXCEPTION_RECORD*): structured exceptions are not delivered yet; log the
// record (C++ throws are code 0xE06D7363) and stop.
MCX_IMPORT(RtlRaiseException) {
    uint32_t r = ctx.r3.u32;
    if (load32(r) == 0x406D1388) {          // MSVC "set thread name" notice for a debugger: name it in the log
        uint32_t info = r + 20;             // parameters: type 0x1000, name, thread id, flags
        if (load32(info) == 0x1000 && load32(info + 4))
            log("thread %u named \"%s\"", load32(info + 8) == 0xFFFFFFFF ? 0 : load32(info + 8), ptr<char>(load32(info + 4)));
        return;
    }
    fatal("guest raised exception 0x%08X (flags 0x%X, address 0x%08X, %u parameters: 0x%08X 0x%08X 0x%08X)",
          load32(r), load32(r + 4), load32(r + 12), load32(r + 16), load32(r + 20), load32(r + 24), load32(r + 28));
}

// RtlMultiByteToUnicodeN(unicode*, max bytes, written*, multibyte*, bytes) (Latin-1)
MCX_IMPORT(RtlMultiByteToUnicodeN) {
    uint32_t dst = ctx.r3.u32, max = ctx.r4.u32 / 2, writtenOut = ctx.r5.u32, src = ctx.r6.u32;
    uint32_t n = ctx.r7.u32 < max ? ctx.r7.u32 : max;
    for (uint32_t i = 0; i < n; i++) store16(dst + i * 2, load8(src + i));
    if (writtenOut) store32(writtenOut, n * 2);
    ctx.r3.u64 = STATUS_SUCCESS;
}
// RtlUnicodeToMultiByteN(multibyte*, max bytes, written*, unicode*, unicode bytes)
MCX_IMPORT(RtlUnicodeToMultiByteN) {
    uint32_t dst = ctx.r3.u32, max = ctx.r4.u32, writtenOut = ctx.r5.u32, src = ctx.r6.u32, chars = ctx.r7.u32 / 2;
    uint32_t n = chars < max ? chars : max;
    for (uint32_t i = 0; i < n; i++) { uint16_t c = load16(src + i * 2); store8(dst + i, c < 0x100 ? uint8_t(c) : '?'); }
    if (writtenOut) store32(writtenOut, n);
    ctx.r3.u64 = STATUS_SUCCESS;
}
// RtlTimeFieldsToTime(TIME_FIELDS*, time*) -> BOOLEAN
MCX_IMPORT(RtlTimeFieldsToTime) {
    uint32_t f = ctx.r3.u32;
    std::tm tm{};
    tm.tm_year = load16(f) - 1900; tm.tm_mon = load16(f + 2) - 1; tm.tm_mday = load16(f + 4);
    tm.tm_hour = load16(f + 6); tm.tm_min = load16(f + 8); tm.tm_sec = load16(f + 10);
    time_t secs = timegm(&tm);
    store64(ctx.r4.u32, (uint64_t(secs) + 11644473600ull) * 10000000ull + uint64_t(load16(f + 12)) * 10000);
    ctx.r3.u64 = 1;
}
