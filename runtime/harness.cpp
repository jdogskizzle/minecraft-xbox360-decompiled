// The differential test harness (sdk/include/mcx/harness.h). MCX_HARNESS=<runs per method> starts it
// once the game has created its registries, instead of letting the title go on.
//   MCX_HARNESS_SEED=<n>      random seed (default 1)
//   MCX_HARNESS_ONLY=<text>   only methods whose name contains the text
//   MCX_HARNESS_VERBOSE=1     print every difference, not just the first few of each method
#include "guest.h"
#include <mcx/harness.h>
#include <algorithm>
#include <csetjmp>
#include <csignal>
#include "thread.h"
#include <chrono>
#include <map>
#include <poll.h>
#include <sys/wait.h>
#include <unistd.h>
#include <thread>

namespace mcx::harness {

thread_local __jmp_buf_tag* guard = nullptr;
thread_local uint32_t faultAddress = 0;      // set while guarded() runs; the fault handler jumps to it

namespace {
constexpr uint32_t BLOCK = 0x5000, OBJECT = 0x0, OBJECT_SIZE = 0x2000, LEVEL = 0x2000, LEVEL_SIZE = 0x800,
                   SYNCHED = 0x2800, VTABLE = 0x2C00, ITEMS = 0x3000, ITEM_COUNT = 64;
uint32_t noop = 0;
std::vector<Case>& cases() { static std::vector<Case> v; return v; }

// Memory that does not matter to the code but must not make a difference: random words, mostly
// small numbers and plausible floats so that arithmetic on them behaves.
void scramble(uint32_t at, uint32_t size, Rng& rng) {
    for (uint32_t o = 0; o < size; o += 4) {
        uint32_t v;
        switch (rng.next() % 10) {
            case 0: case 1: case 2: case 3: v = rng.next() % 64; break;
            case 4: case 5: case 6: { float f = rng.real(-100, 100); std::memcpy(&v, &f, 4); break; }
            case 7: v = 0; break;
            default: v = rng.next();
        }
        store32(at + o, v);
    }
}
} // namespace

std::vector<uint32_t>& needed() { static std::vector<uint32_t> v; return v; }
struct Item { uint32_t accessorGlobal, vtable; };      // a synched value the entities use, and its item class
std::vector<Item>& items() { static std::vector<Item> v; return v; }
uint32_t defaultItemVtable = 0;
void noopFunction(uint32_t address) { noop = address; }
void requireInitialised(uint32_t address) { needed().push_back(address); }
void declareData(uint32_t accessorGlobal, uint32_t itemVtable) { items().push_back({accessorGlobal, itemVtable}); if (!defaultItemVtable) defaultItemVtable = itemVtable; }
void add(Case c) { cases().push_back(std::move(c)); }

Sandbox::~Sandbox() { for (uint32_t b : block) if (b) mcx::free(b); }

bool prepare(Sandbox& sandbox, uint32_t vtable, Rng& rng) {
    if (!noop) return false;
    uint64_t seed = rng.next();
    for (int copy = 0; copy < 2; copy++) {
        Rng r{seed * 2 + 1};
        uint32_t block = sandbox.block[copy] = alloc(BLOCK, 0x100);
        scramble(block, BLOCK, r);
        store32(block + OBJECT, vtable);
        // the world: only whether this is a client matters so far
        store32(block + OBJECT + 0xF8, block + LEVEL);
        store8(block + LEVEL + 0x15C, r.next() & 1);
        // the synched values: the owner, then one item per value; each item is an object of the game's own
        // item class for that value's type, so that setting one runs the game's code
        store32(block + OBJECT + 0x1F8, block + SYNCHED);
        store32(block + SYNCHED, block + OBJECT);
        for (uint32_t i = 0; i < ITEM_COUNT; i++) {
            store32(block + SYNCHED + 4 + 4 * i, block + ITEMS + 16 * i);
            store32(block + ITEMS + 16 * i, defaultItemVtable);
        }
        for (const Item& item : items()) {
            uint32_t accessor = load32(item.accessorGlobal), id = accessor ? load32(accessor) : ITEM_COUNT;
            if (id < ITEM_COUNT) { store32(block + ITEMS + 16 * id, item.vtable); store32(block + ITEMS + 16 * id + 4, accessor); }
        }
        sandbox.object[copy] = block + OBJECT;
    }
    return true;
}

std::string differences(const Sandbox& sandbox) {
    // addresses inside the copy's own block are made relative so that the two copies compare equal
    auto word = [&](int copy, uint32_t offset) {
        uint32_t v = load32(sandbox.block[copy] + offset);
        return (v >= sandbox.block[copy] && v < sandbox.block[copy] + BLOCK) ? v - sandbox.block[copy] : v;
    };
    for (uint32_t o = 0; o < BLOCK; o += 4) {
        if (load32(sandbox.block[0] + o) == load32(sandbox.block[1] + o)) continue;   // untouched, or the same value
        uint32_t a = word(0, o), b = word(1, o);
        if (a == b) continue;
        // two allocations the code made for itself can't have the same address: the same size will do
        uint32_t baseA, sizeA, baseB, sizeB;
        if (gameHeapContaining(a, baseA, sizeA) && gameHeapContaining(b, baseB, sizeB) && sizeA == sizeB && a - baseA == b - baseB) continue;
        char text[160];
        const char* where = o < OBJECT_SIZE ? "object" : o < SYNCHED ? "level" : o < ITEMS ? "synched table" : "synched value";
        uint32_t at = o < OBJECT_SIZE ? o : o < SYNCHED ? o - LEVEL : o < ITEMS ? o - SYNCHED : o - ITEMS;
        std::snprintf(text, sizeof text, "%s +0x%X differs: 0x%08X in the game, 0x%08X in the rewrite", where, at, a, b);
        return text;
    }
    return "";
}

bool guarded(const std::function<void()>& f) {
    sigjmp_buf jump;
    if (sigsetjmp(jump, 1)) { guard = nullptr; return false; }
    guard = jump;
    f();
    guard = nullptr;
    return true;
}

// Starts on its own thread, and waits until the game has created the globals the rewritten code uses.
void start() {
    startHostThread([] {
        static GuestThread thread;
        setupThread(thread, 0x100000);
        setCurrentThread(&thread);
        abi::current() = &thread.ctx;      // the SDK calls the game through the running thread's context
        for (int waited = 0;; waited++) {
            bool ready = true;
            for (uint32_t a : needed()) ready = ready && load32(a) != 0;
            if (ready) break;
            if (waited > 600) fatal("harness: the game did not create its entity data in 10 minutes");
            std::this_thread::sleep_for(std::chrono::seconds(1));
        }
        int rc = runAll();
        std::fflush(stderr);
        std::_Exit(rc);
    }, false);
}

int runAll() {
    int runs = std::max(1, atoi(getenv("MCX_HARNESS")));
    uint64_t seed = getenv("MCX_HARNESS_SEED") ? strtoull(getenv("MCX_HARNESS_SEED"), nullptr, 0) : 1;
    const char* only = getenv("MCX_HARNESS_ONLY");
    bool verbose = getenv("MCX_HARNESS_VERBOSE") && *getenv("MCX_HARNESS_VERBOSE") == '1';
    log("harness: %zu rewritten methods, %d runs each, seed %llu", cases().size(), runs, (unsigned long long)seed);
    int tested = 0, clean = 0, different = 0, untestable = 0, totalRuns = 0;
    for (Case& c : cases()) {
        if (only && c.name.find(only) == std::string::npos) continue;
        int same = 0, diff = 0, fault = 0;
        std::string first, faulted;
        auto seedFor = [&](int run) { return Rng{seed * 1000003 + std::hash<std::string>{}(c.name) * 31 + uint64_t(run) * 7919 + 1}; };
        // The game's code is given artificial objects and may write through garbage pointers, so the
        // runs happen in a copy of the process (fork); a crash or hang there costs one run, not the game.
        for (int start = 0; start < runs;) {
            int fds[2];
            if (pipe(fds)) fatal("harness: pipe failed");
            std::fflush(stderr);
            pid_t child = fork();
            if (child == 0) {
                close(fds[0]);
                for (int i = start; i < runs; i++) {
                    Rng rng = seedFor(i);
                    std::string detail;
                    Verdict v = c.run(rng, detail);
                    std::string line = std::to_string(i) + (v == Verdict::Same ? " S " : v == Verdict::Fault ? " F " : " D ") + detail + "\n";
                    if (write(fds[1], line.data(), line.size()) < 0) _exit(1);
                }
                _exit(0);
            }
            close(fds[1]);
            std::string pending;
            int last = start - 1;
            for (;;) {
                struct pollfd p{fds[0], POLLIN, 0};
                if (poll(&p, 1, 20000) <= 0) { kill(child, SIGKILL); break; }       // a hang
                char buf[4096];
                ssize_t n = read(fds[0], buf, sizeof buf);
                if (n <= 0) break;
                pending.append(buf, size_t(n));
                for (size_t nl; (nl = pending.find('\n')) != std::string::npos; pending.erase(0, nl + 1)) {
                    int run = atoi(pending.c_str());
                    char kind = pending[pending.find(' ') + 1];
                    std::string detail = pending.substr(pending.find(' ') + 3, nl - pending.find(' ') - 3);
                    last = run;
                    if (kind == 'S') same++;
                    else if (kind == 'F') { if (!fault++) faulted = detail; }
                    else {
                        if (!diff++) first = detail;
                        if (verbose) log("harness: %s: %s", c.name.c_str(), detail.c_str());
                    }
                }
            }
            close(fds[0]);
            int status; waitpid(child, &status, 0);
            if (last < runs - 1 && !(WIFEXITED(status) && WEXITSTATUS(status) == 0)) {   // the run after the last report ended the process
                if (!fault++) faulted = "the game's code stopped the process";
                last++;
            }
            start = last + 1;
        }
        totalRuns += same + diff;
        if (diff) { different++; log("harness: DIFFERENT %-44s %d of %d runs; first: %s", c.name.c_str(), diff, same + diff, first.c_str()); }
        else if (same) { clean++; log("harness: same      %-44s %d runs%s", c.name.c_str(), same, fault ? (", " + std::to_string(fault) + " not runnable: " + faulted).c_str() : ""); }
        else { untestable++; log("harness: needs a world %-39s (%s)", c.name.c_str(), faulted.c_str()); }
        tested++;
    }
    log("harness: %d methods: %d identical, %d different, %d need a real world; %d runs compared", tested, clean, different, untestable, totalRuns);
    return different ? 1 : 0;
}

} // namespace mcx::harness

namespace mcx::harness {
std::string where() { char t[32]; std::snprintf(t, sizeof t, "guest address 0x%08X", faultAddress); return t; }
}
