// PC runtime entry: loads a title's default.xex (decrypted, decompressed and patched by the
// XenonUtils loader) into guest memory, fills the recompiled-function table and the kernel
// variable imports, and runs the title's entry point on a guest main thread.
//
// usage: mcx <default.xex> <game directory> <title update files directory> <user data directory>
#include <execinfo.h>
#include <ucontext.h>
#include <filesystem>
#include <sys/syscall.h>
#include <unistd.h>
#include <sys/mman.h>
#include <csetjmp>
#include "guest.h"
#include "thread.h"
#include "gpu.h"
#include <xex.h>
#include <image.h>
#include <chrono>
#include <csignal>
#include <thread>
#include <cstdarg>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iterator>
#include <string>
#include <unordered_map>
#include <vector>

extern std::unordered_map<size_t, const char*> XamExports, XboxKernelExports;

namespace mcx::harness::undo { bool keepPage(uint32_t address); }          // harness.cpp: true if a write there failed only because the harness watches memory

namespace mcx {

int selfTest();
void pumpEvents();
std::string g_gameDir, g_updateDir, g_userDir;
std::vector<std::pair<std::string, std::pair<uint32_t, uint32_t>>> g_resources;   // name -> (address, size)

bool moduleResource(const char* name, uint32_t& a, uint32_t& size) {
    for (auto& [n, r] : g_resources) if (n == name) { a = r.first; size = r.second; return true; }
    return false;
}

void log(const char* fmt, ...) {
    va_list ap; va_start(ap, fmt);
    std::fputs("[mcx] ", stderr); std::vfprintf(stderr, fmt, ap); std::fputc('\n', stderr);
    va_end(ap);
}

static constexpr int MOST_FRAMES_SHOWN = 40;

void fatal(const char* fmt, ...) {
    if (harness::guard) {            // the test harness gave the game's code an object it could not work with
        harness::faultAddress = 0;
        harness::faultWasNull = false;
        harness::faultWasDivision = false;
        va_list ap; va_start(ap, fmt);
        std::vsnprintf(harness::fatalText, sizeof harness::fatalText, fmt, ap);
        va_end(ap);
        siglongjmp(harness::guard, 1);
    }
    va_list ap; va_start(ap, fmt);
    std::fputs("[mcx] fatal: ", stderr); std::vfprintf(stderr, fmt, ap); std::fputc('\n', stderr);
    va_end(ap);
    if (GuestThread* t = currentThread())
        std::fprintf(stderr, "[mcx]   guest thread %u, lr 0x%08X\n", t->id, t->ctx.lr == 0 ? 0u : uint32_t(t->ctx.lr));
    // which functions led here, the game's and the rewritten ones
    void* frames[MOST_FRAMES_SHOWN];
    std::fflush(stderr);
    backtrace_symbols_fd(frames, backtrace(frames, MOST_FRAMES_SHOWN), 2);
    std::fflush(stderr);
    std::_Exit(1);
}

namespace {

uint32_t g_timeStampBundle;

// KeTimeStampBundle: interrupt time and system time (FILETIME units) and a millisecond tick
// count, which the kernel updates every millisecond; a host thread does it here.
void startTimeStampBundle() {
    if (!g_timeStampBundle) return;
    std::thread([] {
        auto start = std::chrono::steady_clock::now();
        for (;;) {
            auto now = std::chrono::steady_clock::now();
            uint64_t ticks100ns = uint64_t(std::chrono::duration_cast<std::chrono::nanoseconds>(now - start).count() / 100);
            uint64_t system = uint64_t(std::chrono::duration_cast<std::chrono::nanoseconds>(
                std::chrono::system_clock::now().time_since_epoch()).count() / 100) + 116444736000000000ull;
            store64(g_timeStampBundle + 0x00, ticks100ns);
            store64(g_timeStampBundle + 0x08, system);
            store32(g_timeStampBundle + 0x10, uint32_t(ticks100ns / 10000));
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
        }
    }).detach();
}

// Kernel data the game imports by address (variable imports): each gets a zeroed guest block,
// with the few fields titles read filled in.
uint32_t variableImport(const char* name) {
    uint32_t a = alloc(0x400);
    std::string n = name ? name : "";
    if (n == "XboxHardwareInfo") { store32(a, 0x20); store8(a + 4, 6); }         // flags, CPU count
    else if (n == "KeDebugMonitorData" || n == "KeCertMonitorData") {}
    else if (n == "XboxKrnlVersion") { store16(a, 2); store16(a + 2, 0xFFFF); store16(a + 4, 0x4497); }
    else if (n == "ExLoadedImageName") { std::strcpy(ptr<char>(a), "\\Device\\Harddisk0\\Partition1\\default.xex"); }
    else if (n == "ExLoadedCommandLine") { std::strcpy(ptr<char>(a), "\"default.xex\""); }
    else if (n == "VdGpuClockInMHz") { store32(a, 500); }
    else if (n == "KeTimeStampBundle") { g_timeStampBundle = a; }
    return a;
}

void resolveVariableImports(const std::vector<uint8_t>& xex) {
    auto* header = static_cast<const Xex2ImportHeader*>(getOptHeaderPtr(xex.data(), XEX_HEADER_IMPORT_LIBRARIES));
    if (!header) return;
    std::vector<const char*> libs;
    const char* strings = reinterpret_cast<const char*>(header + 1);
    for (uint32_t i = 0, off = 0; i < header->numImports; i++) {
        libs.push_back(strings + off);
        off += (std::strlen(strings + off) + 1 + 3) & ~3u;
    }
    auto* lib = reinterpret_cast<const Xex2ImportLibrary*>(reinterpret_cast<const char*>(header) + sizeof(Xex2ImportHeader) + header->sizeOfStringTable);
    for (const char* libName : libs) {
        auto* descriptors = reinterpret_cast<const Xex2ImportDescriptor*>(lib + 1);
        auto& names = std::strcmp(libName, "xam.xex") == 0 ? XamExports : XboxKernelExports;
        // Each function import has two records: an address-table slot (type 0) followed by its
        // thunk (type 1), which the loader rewrote as `nop; nop; nop; blr` (a recompiled call).
        // The slot gets the thunk's address; a type-0 record without a thunk is a variable.
        // (The loader left the records byte-swapped to host order.)
        constexpr uint32_t REWRITTEN_THUNK = 0x00000060;
        for (uint32_t k = 0; k < lib->numberOfImports; k++) {
            uint32_t slot = descriptors[k].firstThunk;
            uint32_t record = *ptr<uint32_t>(slot);
            if (record == REWRITTEN_THUNK || record >> 24 != 0) continue;
            if (k + 1 < lib->numberOfImports && *ptr<uint32_t>(descriptors[k + 1].firstThunk) == REWRITTEN_THUNK) {
                store32(slot, descriptors[k + 1].firstThunk);
                continue;
            }
            auto n = names.find(record & 0xFFFF);
            const char* name = n == names.end() ? "?" : n->second;
            if (std::strncmp(name, "__imp__", 7) == 0) name += 7;
            uint32_t a = variableImport(name);
            store32(slot, a);
            log("variable import %s!%s -> 0x%08X", libName, name, a);
        }
        lib = reinterpret_cast<const Xex2ImportLibrary*>(reinterpret_cast<const char*>(lib + 1) + lib->numberOfImports * sizeof(Xex2ImportDescriptor));
    }
}

// Which functions every thread of the program is in: each one writes it itself, one after the other.
void showCalls(int) {
    void* frames[MOST_FRAMES_SHOWN];
    std::fprintf(stderr, "[mcx] calls of thread %ld:\n", long(syscall(SYS_gettid)));
    backtrace_symbols_fd(frames, backtrace(frames, MOST_FRAMES_SHOWN), 2);
}
void showAllCalls() {
    constexpr useconds_t TIME_TO_WRITE = 20000;
    signal(SIGUSR2, showCalls);
    for (const auto& entry : std::filesystem::directory_iterator("/proc/self/task")) {
        syscall(SYS_tgkill, getpid(), std::atoi(entry.path().filename().c_str()), SIGUSR2);
        usleep(TIME_TO_WRITE);
    }
}

void onInterrupt(int) {
    std::fputs("[mcx] interrupted; guest threads:\n", stderr);
    dumpThreads();
    showAllCalls();
    std::_Exit(130);
}

// After a call of nothing (a function pointer that is null) the stack cannot be followed from where the program is: go back to the caller,
// whose address is the last thing on the stack.
void returnFromCallOfNothing(void* context) {
    constexpr greg_t FIRST_PAGES = 0x10000;
    greg_t* registers = static_cast<ucontext_t*>(context)->uc_mcontext.gregs;
    if (registers[REG_RIP] >= FIRST_PAGES) return;
    std::fputs("[mcx] a function that does not exist was called\n", stderr);
    registers[REG_RIP] = *reinterpret_cast<greg_t*>(registers[REG_RSP]);
    registers[REG_RSP] += sizeof(greg_t);
}

void onFault(int sig, siginfo_t* info, void* context) {
    if (sig == SIGSEGV) {
        const uintptr_t at = reinterpret_cast<uintptr_t>(info->si_addr), base = reinterpret_cast<uintptr_t>(g_base);
        if (at >= base && at < base + 0x100000000ull && harness::undo::keepPage(uint32_t(at - base))) return;          // memory the harness watches
    }
    if (harness::guard) {
        uintptr_t at = reinterpret_cast<uintptr_t>(info->si_addr), base = reinterpret_cast<uintptr_t>(g_base);
        harness::fatalText[0] = 0;
        harness::faultWasNull = at < 0x10000 && sig == SIGSEGV;
        harness::faultWasDivision = sig == SIGFPE;
        harness::faultAddress = at >= base && at < base + 0x100000000ull ? uint32_t(at - base) : 0;
        if (getenv("MCX_HARNESS_DEBUG")) std::fprintf(stderr, "[mcx] harness fault: signal %d, host %p, guest 0x%08X\n", sig, info->si_addr, harness::faultAddress);
        if (harness::faultAddress && !(harness::nullPageClosed && harness::faultAddress < 0x1000) && harness::demandPage(harness::faultAddress)) return;     // memory the artificial object pointed at: zeros
        siglongjmp(harness::guard, 1);
    }
    returnFromCallOfNothing(context);
    uintptr_t a = reinterpret_cast<uintptr_t>(info->si_addr), b = reinterpret_cast<uintptr_t>(g_base);
    if (a >= b && a < b + 0x100000000ull) fatal("signal %d at guest address 0x%08X", sig, uint32_t(a - b));
    fatal("signal %d at host address %p", sig, info->si_addr);
}

} // namespace
} // namespace mcx

using namespace mcx;

// For finding out which rewritten method makes a run go wrong: MCX_MOD_LEFT_TO_THE_GAME names a file with pairs of places in this program
// (tools/rewrite/left_to_the_game.py writes it). The function at the first is made to go on to the one at the second: a rewritten method
// to the game's own code. The first line is the place of leaveToTheGame itself.
extern "C" __attribute__((noinline, used)) void leaveToTheGame() {
    const char* path = getenv("MCX_MOD_LEFT_TO_THE_GAME");
    if (!path || !*path) return;
    std::ifstream file(path);
    if (!file) fatal("cannot open %s", path);
    uint64_t own = 0, from = 0, to = 0;
    file >> std::hex >> own;
    uint8_t* start = reinterpret_cast<uint8_t*>(&leaveToTheGame) - own;
    const uintptr_t pageSize = uintptr_t(sysconf(_SC_PAGESIZE));
    while (file >> from >> to) {
        uint8_t* place = start + from;
        const uint64_t target = reinterpret_cast<uint64_t>(start + to);
        uint8_t jump[] = {0x48, 0xB8, 0, 0, 0, 0, 0, 0, 0, 0, 0xFF, 0xE0};          // mov rax, target; jmp rax
        std::memcpy(jump + 2, &target, sizeof target);
        void* page = reinterpret_cast<void*>(reinterpret_cast<uintptr_t>(place) & ~(pageSize - 1));
        if (mprotect(page, 2 * pageSize, PROT_READ | PROT_WRITE | PROT_EXEC)) fatal("cannot change the function at %llx", (unsigned long long)from);
        std::memcpy(place, jump, sizeof jump);
    }
}

int main(int argc, char** argv) {
    if (argc < 5) { std::fprintf(stderr, "usage: %s <default.xex> <game dir> <title update files dir> <user data dir>\n", argv[0]); return 2; }
    g_gameDir = argv[2]; g_updateDir = argv[3]; g_userDir = argv[4];
    std::ifstream f(argv[1], std::ios::binary);
    if (!f) fatal("cannot open %s", argv[1]);
    std::vector<uint8_t> xex((std::istreambuf_iterator<char>(f)), {});

    leaveToTheGame();
    struct sigaction sa{};
    sa.sa_sigaction = onFault; sa.sa_flags = SA_SIGINFO | SA_ONSTACK;
    sigaction(SIGSEGV, &sa, nullptr); sigaction(SIGBUS, &sa, nullptr); sigaction(SIGILL, &sa, nullptr); sigaction(SIGFPE, &sa, nullptr);
    signal(SIGINT, onInterrupt);

    memoryInit();
    Image image = Xex2LoadImage(xex.data(), xex.size());
    if (!image.data || image.base != PPC_IMAGE_BASE || image.size > PPC_IMAGE_SIZE)
        fatal("%s is not the executable this build was recompiled from", argv[1]);
    std::memcpy(g_base + image.base, image.data.get(), image.size);
    size_t functions = 0;
    for (PPCFuncMapping* m = PPCFuncMappings; m->host; ++m, ++functions) PPC_LOOKUP_FUNC(g_base, m->guest) = m->host;
    log("image 0x%08zX (+0x%X), %zu functions, entry 0x%08zX", image.base, image.size, functions, image.entry_point);
    resolveVariableImports(xex);
    if (auto* res = static_cast<const uint8_t*>(getOptHeaderPtr(xex.data(), XEX_HEADER_RESOURCE_INFO))) {
        uint32_t size = __builtin_bswap32(*reinterpret_cast<const uint32_t*>(res));
        for (uint32_t o = 4; o + 16 <= size; o += 16) {
            std::string name(reinterpret_cast<const char*>(res + o), strnlen(reinterpret_cast<const char*>(res + o), 8));
            uint32_t a = __builtin_bswap32(*reinterpret_cast<const uint32_t*>(res + o + 8));
            uint32_t s = __builtin_bswap32(*reinterpret_cast<const uint32_t*>(res + o + 12));
            g_resources.push_back({name, {a, s}});
        }
    }
    startTimeStampBundle();
    bool windowed = getenv("MCX_WINDOW") && *getenv("MCX_WINDOW") == '1';
    gpu::init(windowed);

    if (getenv("MCX_SELFTEST")) {
        int rc = 0;
        startHostThread([&rc] { rc = selfTest(); }, true);
        return rc;
    }

    uint32_t entry = uint32_t(image.entry_point);
    // windowed: the game runs on its own thread and this one pumps window and input events
    startHostThread([entry] {
        static GuestThread main;
        setupThread(main, 0x100000);
        setCurrentThread(&main);
        call(main.ctx, entry);
        log("entry point returned 0x%08X", main.ctx.r3.u32);
        std::fflush(stderr);
        std::_Exit(0);
    }, !windowed);
    for (;;) { pumpEvents(); std::this_thread::sleep_for(std::chrono::milliseconds(4)); }
}
