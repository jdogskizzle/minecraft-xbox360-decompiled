// Differential test harness: runs the game's original code and a rewritten method on identical
// copies of an object, with the same arguments, and compares the return value and every byte
// either one wrote. Nothing but the game's start-up runs: no world, no renderer.
//
// The generated glue registers every rewritten method here (tools/bind/bind.py).
// Run it with MCX_HARNESS=<runs per method>; see runtime/harness.cpp for the environment variables.
#pragma once
#include <mcx/sdk.h>
#include <bit>
#include <cstring>
#include <functional>
#include <vector>
#include <string>
#include <tuple>
#include <type_traits>

namespace mcx::harness {

struct Rng {
    uint64_t state;
    uint32_t next() { state = state * 6364136223846793005ull + 1442695040888963407ull; return uint32_t(state >> 33); }
    float real(float lo, float hi) { return lo + (hi - lo) * (next() / 2147483648.0f); }
};

// One object with its own world and synched values (fixtures). The game's code runs on it first; then the
// memory is put back as it was, and the rewrite runs on the same object at the same addresses.
struct Sandbox {
    uint32_t block[2] = {0, 0};        // guest address of the memory (both entries are the same block)
    uint32_t object[2] = {0, 0};       // the object inside it
    std::vector<uint8_t> initial, afterGame;
    std::vector<uint8_t> below;        // the memory just under the block: a method of a second base gets `this` at the block, and reaches back into it
    ~Sandbox();
};
void between(Sandbox& sandbox);        // keeps what the game's code left, and restores the memory it started from
bool prepare(Sandbox& sandbox, uint32_t vtable, Rng& rng);
void keepWhatIsAt(const Sandbox& sandbox, uint32_t address);      // memory outside the sandbox that the run may change
uint32_t argumentObject(const Sandbox& sandbox, int copy, int index);   // an artificial object for a pointer argument (each argument gets its own)
// Zeroes the unused guest stack, so that a variable the game's code reads before anything has set it (a value
// a mocked call would have filled in) is the same, zero, on both sides.
inline void clearStack() {
    uint32_t top = abi::require().r1.u32;
    std::memset(g_base + top - 0x4000, 0, 0x4000);
}
// The first difference between the two copies' memory ("" when identical)
std::string differences(const Sandbox& sandbox);
// Runs f; false if it faulted (the game's code was given an object too artificial for it)
bool guarded(const std::function<void()>& f);
std::string where();                       // the address of the last fault

class MockRun;
// Whether the last guarded run ended where the test itself stops the code (it throws, starts another program, or is in a loop that made-up
// answers never end), in the try that compares what the two versions do until then.
bool stoppedByTheTest(const MockRun& run);
bool dividedByZero();                      // whether the last fault was a division by zero
struct NeutralObject { NeutralObject(); ~NeutralObject(); };        // for a function that makes objects: what it is given is no object of its class
bool faultedAtNull();                      // whether the last fault was a read or write through a null pointer of the host
void gameRepeats();                        // the rewrite is through: what follows is the game's own code again
extern bool gameTwice;                      // run the game's code again in place of the rewrite, to see whether it gets through a second time
struct NullPageClosed { NullPageClosed(); ~NullPageClosed(); };      // makes page 0 of the game's memory inaccessible for a while

enum class Verdict { Same, Different, Fault };
// mocked: calls out of the method are recorded and answered with canned values instead of running
// (needs the harness build, MCX_HARNESS_BUILD=1); otherwise the game's code runs for real.
struct Case {
    std::string name;
    std::function<Verdict(Rng&, std::string&, bool mocked)> run;
};

// The calls one run made while mocking was on: who was called and with what.
class MockRun {
public:
    MockRun(uint32_t entry, bool entered, const Sandbox& sandbox, int copy, uint64_t seed);
    ~MockRun();
    void on();        // start answering calls on this thread
    void off();
    struct Impl;
    Impl* impl;
};
bool mockingAvailable();
void mockWhenCalled(uint32_t address);                       // a rewritten method that another one's test answers for, like the game's own functions
void registerTransparent(uint32_t address);                  // a rewritten method: runs for real even when mocking
std::string compareCalls(const MockRun& game, const MockRun& rewrite, const MockRun* gameBefore = nullptr);      // what differs between the two runs of the game's code is left out
// Two runs of the game's own code can differ too (where a buffer was allocated): such words, when the second run is compared
// with the rewrite, say nothing about it. `first` is the memory the first run left.
void leaveOutWhatVaries(Sandbox& sandbox, const std::vector<uint8_t>& first);
void add(Case c);
void requireInitialised(uint32_t address);   // a global the game fills in later (a pointer): the harness waits for it
void declareData(uint32_t accessorGlobal, uint32_t itemVtable, bool flag);   // a synched value and the game's item class for its type
void noopFunction(uint32_t address);
void declareSecondBase(uint32_t primary, uint32_t offset, uint32_t vtable);   // fixtures give the object this vtable at this offset too       // a game function that does nothing (the fixtures' notification slot)

// Data with a shape for a class whose code walks it (random words would be an endless list). `key` is what the harness knows
// the method by: its class's vtable, or the function's address. The word at `offset` of the object (argument -1) or of a
// pointer argument leads to it.
enum class Fixture {
    List,           // a begin and an end: up to four objects, among them the ones the arguments point at
    Table,          // a pointer to small numbers
    Image,          // a pointer to a big table that is only read, in which every place holds something else (the game's own constants)
    Ring,           // the head of a linked list with up to three nodes, each with an object at +8
    Definition,     // a pointer to an object with a List at +4 and Tables at +0x1C and +0x20 and an Image at +0x14 (a BlockStateDefinition)
    Number,         // a small number, for what is used as an index
    Lists,          // a begin and an end: up to three pointers to Lists of a few numbers
    Combinations,   // a pointer to Lists, then a place in each of them, how many, room for the numbers there, how many (a Cartesian product's iterator)
    Object,         // a pointer to an object whose calls are mocked
    Level,          // a pointer to the sandbox's level
    Place,          // three numbers: a block position, inside the world's height or just outside it
    Grid,           // a pointer to rows of objects (some missing) and their number; the two words before it are where the grid starts
    Bounds,         // a BlockStateCache: a small box, the box asked for, and the two arrays with a place for every block in it
    Material,       // not in the object, but at that offset in the object mocked calls return: water, lava, air or something else
};
// Global data that the game fills in the first time it is asked for: empty at the start of every run.
void declareFilledOnce(uint32_t address, uint32_t bytes);
void declareFixture(uint32_t key, int argument, uint32_t offset, Fixture kind);

// A method whose parameters this file cannot make up: listed, so that nobody takes it for tested.
inline void addUntested(const char* name) {
    add({name, [](Rng&, std::string& detail, bool) { detail = "not tested: the harness cannot make its arguments (is a pointer declared as a number?)"; return Verdict::Fault; }});
}

// Memory for an argument too big for the sandbox (its class says how big, as `testBytes`), the same for both runs:
// block ids of the game's own blocks. What the runs leave in it is compared.
uint32_t bigArgument(Rng& rng, int copy, int index, uint32_t bytes);

extern bool callsAreMocked;      // in the run being prepared

template <class T> T generate(Rng& rng, const Sandbox& sandbox, int copy, int index) {
    if constexpr (requires { std::remove_pointer_t<T>::testBytes; }) return fromAddress<std::remove_pointer_t<T>>(bigArgument(rng, copy, index, std::remove_pointer_t<T>::testBytes));
    else if constexpr (std::is_pointer_v<T>) return fromAddress<std::remove_pointer_t<T>>(argumentObject(sandbox, copy, index));
    else if constexpr (std::is_same_v<T, bool>) return rng.next() & 1;
    else if constexpr (std::is_class_v<T>) {          // a structure given by value: numbers of the game's in every word
        uint32_t words[sizeof(T) / sizeof(uint32_t)];
        for (uint32_t& word : words) word = __builtin_bswap32(std::bit_cast<uint32_t>(rng.real(-10, 10)));
        return std::bit_cast<T>(words);
    }
    else if constexpr (std::is_floating_point_v<T>) {
        static const float common[] = {0, 1, -1, 0.5f, 2, 3, 10, 100};
        switch (rng.next() % 3) {
            case 0: return common[rng.next() % 8];
            case 1: return T(rng.real(-50, 50));
            default: return T(rng.real(0, 10));
        }
    } else {
        switch (rng.next() % 3) {
            case 0: return T(rng.next() % 4);
            case 1: return T(int(rng.next() % 200) - 100);
            default:
                if constexpr (sizeof(T) == 8) return T(uint64_t(rng.next()) << 32 | rng.next());
                else return T(rng.next());
        }
    }
}

// What a test can make up: numbers, pointers, and structures of plain words that are given by value.
template <class T> constexpr bool canBeMade = std::is_arithmetic_v<T> || std::is_pointer_v<T> || (std::is_class_v<T> && std::is_trivially_copyable_v<T> && sizeof(T) % sizeof(uint32_t) == 0);

constexpr uint32_t JUNK = 0x5A17C3E9;      // for the upper halves of registers that hold a word

template <class R> bool same(const R& a, const R& b) { return std::memcmp(&a, &b, sizeof(R)) == 0; }
template <class R> std::string show(const R& v) {
    if constexpr (std::is_pointer_v<R>) return "address " + std::to_string(uint32_t(reinterpret_cast<const uint8_t*>(v) - g_base));
    else if constexpr (std::is_arithmetic_v<R>) return std::to_string(v);
    else return "a value";
}

// Two results that are not equal but mean the same: addresses on the stack (left over from a call), the leftover upper half of a
// register, or the answer of a call where the rewrite keeps the byte that says true or false.
bool sameResult(const Sandbox& sandbox, uint64_t game, uint64_t rewrite, size_t bytes);
template <class R> bool sameResult(const Sandbox& sandbox, const R& game, const R& rewrite) {
    if constexpr (std::is_integral_v<R>) return same(game, rewrite) || sameResult(sandbox, uint64_t(game), uint64_t(rewrite), sizeof(R));
    else return same(game, rewrite);
}

// Tells the parent process that the game's code got through this run, so that a hang or crash after it is the rewrite's.
void gameFinished();

// The core of a registered method: gameCall and rewriteCall each take (sandbox, object, arguments...) and run the
// game's code or the rewrite on that object. `first` is the index of the first ordinary argument among the pointer
// arguments (a hidden result pointer takes index 0 when there is one), so that each pointer gets its own object.
template <uint32_t Address, class R, class C, class... A, class GameCall, class RewriteCall>
void addCase(const char* name, uint32_t vtable, int slot, int first, bool hasPointer, GameCall gameCall, RewriteCall rewriteCall) {
    registerTransparent(Address);
    add({name, [=](Rng& rng, std::string& detail, bool mocked) -> Verdict {
        // With a pointer argument the game's own callees would run on an artificial object and read uninitialised
        // memory, so two runs of the same code need not agree: only the mocked pass is meaningful.
        if (!mocked && hasPointer) { detail = "not run for real: it takes a pointer argument"; return Verdict::Fault; }
        Sandbox sandbox;
        callsAreMocked = mocked;
        if (!prepare(sandbox, vtable, rng)) return Verdict::Fault;
        Rng forGame = rng, forRewrite = rng;
        auto make = [&](Rng& r, int copy) {
            int index = first;
            return std::tuple<A...>{generate<A>(r, sandbox, copy, index++)...};
        };
        std::tuple<A...> gameArgs = make(forGame, 0), rewriteArgs = make(forRewrite, 1);
        rng = forGame;
        // a number may be an address to the code: what lies there is put back after the game's run
        std::apply([&](A... x) { ([&] { if constexpr (std::is_integral_v<A> && sizeof(A) == 4) keepWhatIsAt(sandbox, uint32_t(x)); }(), ...); }, gameArgs);
        uint64_t mockSeed = rng.next() * 2654435761ull + 1;
        MockRun gameCalls(Address, false, sandbox, 0, mockSeed), rewriteCalls(0, true, sandbox, 1, mockSeed);
        struct Switch { MockRun& r; bool active; Switch(MockRun& r, bool a) : r(r), active(a) { if (active) r.on(); } ~Switch() { if (active) r.off(); } };
        C* original = fromAddress<C>(sandbox.object[0]);
        C* rewritten = fromAddress<C>(sandbox.object[1]);
        bool ok;
        std::string returned;
        const auto atStart = abi::require();
        std::string gameStopped;              // why the test stopped the game's code, when what it did until then is compared
        auto stopped = [&](MockRun& run) {
            if (!mocked || !stoppedByTheTest(run)) return false;
            abi::require() = atStart;
            run.off();
            return true;
        };
        std::conditional_t<std::is_void_v<R>, int, R> a{}, b{};
        if constexpr (std::is_void_v<R>) {
            ok = guarded([&] { clearStack(); Switch s(gameCalls, mocked); abi::upperHalves = JUNK; std::apply([&](A... x) { gameCall(sandbox, original, x...); }, gameArgs); });
            if (!ok && stopped(gameCalls)) { gameStopped = where(); ok = true; }
            if (!ok) { detail = "the game's code faulted: " + where(); return Verdict::Fault; }
            between(sandbox);
            gameFinished();
            if (gameTwice) {
                std::memcpy(g_base + sandbox.block[0], sandbox.initial.data(), sandbox.initial.size());
                abi::require().r1.u32 -= 0x400;
                bool through = guarded([&] { clearStack(); std::apply([&](A... x) { (void)gameCall(sandbox, original, x...); }, gameArgs); });
                abi::require().r1.u32 += 0x400;
                return through ? Verdict::Same : Verdict::Fault;
            }
            ok = guarded([&] { clearStack(); Switch s(rewriteCalls, mocked); abi::OverrideScope scope(slot >= 0 ? rewritten : nullptr, slot); std::apply([&](A... x) { rewriteCall(sandbox, rewritten, x...); }, rewriteArgs); });
        } else {
            ok = guarded([&] { clearStack(); Switch s(gameCalls, mocked); abi::upperHalves = JUNK; a = std::apply([&](A... x) { return gameCall(sandbox, original, x...); }, gameArgs); });
            if (!ok && stopped(gameCalls)) { gameStopped = where(); ok = true; }
            if (!ok) { detail = "the game's code faulted: " + where(); return Verdict::Fault; }
            between(sandbox);
            gameFinished();
            if (gameTwice) {
                std::memcpy(g_base + sandbox.block[0], sandbox.initial.data(), sandbox.initial.size());
                abi::require().r1.u32 -= 0x400;
                bool through = guarded([&] { clearStack(); std::apply([&](A... x) { (void)gameCall(sandbox, original, x...); }, gameArgs); });
                abi::require().r1.u32 += 0x400;
                return through ? Verdict::Same : Verdict::Fault;
            }
            ok = guarded([&] { clearStack(); Switch s(rewriteCalls, mocked); abi::OverrideScope scope(slot >= 0 ? rewritten : nullptr, slot); b = std::apply([&](A... x) { return rewriteCall(sandbox, rewritten, x...); }, rewriteArgs); });
            if (ok && gameStopped.empty() && !sameResult(sandbox, a, b)) returned = "returned " + show(a) + " in the game, " + show(b) + " in the rewrite";
        }
        if (!gameStopped.empty()) {
            if (ok) { detail = "only the rewrite goes on where the game's code stops: " + gameStopped; return Verdict::Different; }
            ok = stopped(rewriteCalls) && where() == gameStopped;
        }
        if (!ok) {
            // The game's code got through this run and the rewrite did not: that is a difference, unless (with real
            // callees) the game's code itself does not get through it a second time.
            if (dividedByZero()) { detail = "divides by zero, where the game's code traps"; return Verdict::Fault; }
            detail = "only the rewrite faulted: " + where();
            if (faultedAtNull()) {
                // The rewrite followed a null pointer, which the game's code can do in the test because page 0 is
                // mapped. With that page closed it stops too, if it follows the same null: then there is nothing to compare.
                std::memcpy(g_base + sandbox.block[0], sandbox.initial.data(), sandbox.initial.size());
                MockRun calls(Address, false, sandbox, 0, mockSeed);
                NullPageClosed closed;
                bool through = guarded([&] { clearStack(); Switch s(calls, mocked); std::apply([&](A... x) { (void)gameCall(sandbox, original, x...); }, gameArgs); });
                if (!through) { detail = "both follow a null pointer"; return Verdict::Fault; }
            }
            if (mocked) return Verdict::Different;
            std::memcpy(g_base + sandbox.block[0], sandbox.initial.data(), sandbox.initial.size());
            uint32_t stackTop = abi::require().r1.u32;
            gameRepeats();
            bool repeated = guarded([&] {
                clearStack();
                abi::require().r1.u32 = stackTop - 0x400;
                std::apply([&](A... x) { (void)gameCall(sandbox, original, x...); }, gameArgs);
            });
            abi::require().r1.u32 = stackTop;
            if (repeated) return Verdict::Different;
            detail = "not comparable for real: the game's own code does not get through the same start twice";
            return Verdict::Fault;
        }
        std::string memory = differences(sandbox);
        std::string calls = mocked ? compareCalls(gameCalls, rewriteCalls) : "";
        if (returned.empty() && memory.empty() && calls.empty()) return Verdict::Same;
        if (mocked) {
            // The game's code ran first, and what it changed outside the sandbox (what a menu shows, a cache) was there when the
            // rewrite ran. Now that both ran, the game's code runs again: when it does what the rewrite did, they agree.
            std::vector<uint8_t> first = sandbox.afterGame;
            between(sandbox);
            MockRun againCalls(Address, false, sandbox, 0, mockSeed);
            std::conditional_t<std::is_void_v<R>, int, R> again{};
            bool through = guarded([&] {
                clearStack(); Switch s(againCalls, mocked); abi::upperHalves = JUNK;
                if constexpr (std::is_void_v<R>) std::apply([&](A... x) { gameCall(sandbox, original, x...); }, gameArgs);
                else again = std::apply([&](A... x) { return gameCall(sandbox, original, x...); }, gameArgs);
            });
            if (!through && !gameStopped.empty()) through = stopped(againCalls) && where() == gameStopped;
            if (through) {
                leaveOutWhatVaries(sandbox, first);
                if ((sameResult(sandbox, again, b) || !same(a, again)) && differences(sandbox).empty() && compareCalls(againCalls, rewriteCalls, &gameCalls).empty()) return Verdict::Same;
            }
            sandbox.afterGame = first;
        }
        if (!mocked) {
            // Callees that run for real can depend on state outside the sandbox (a pool of temporary boxes, say).
            // A difference only counts if the game's own code does the same thing twice from the same start.
            std::vector<uint8_t> first = sandbox.afterGame;
            std::memcpy(g_base + sandbox.block[0], sandbox.initial.data(), sandbox.initial.size());
            std::conditional_t<std::is_void_v<R>, int, R> again{};
            // The second time, the stack is somewhere else, as it is for the rewrite: code that reads through a
            // garbage pointer into the stack gives a different answer then, and can't be compared for real.
            uint32_t stackTop = abi::require().r1.u32;
            gameRepeats();
            bool repeated = guarded([&] {
                clearStack();
                abi::require().r1.u32 = stackTop - 0x400;
                if constexpr (std::is_void_v<R>) std::apply([&](A... x) { gameCall(sandbox, original, x...); }, gameArgs);
                else again = std::apply([&](A... x) { return gameCall(sandbox, original, x...); }, gameArgs);
            });
            abi::require().r1.u32 = stackTop;
            bool sameReturn = true;
            if constexpr (!std::is_void_v<R>) sameReturn = same(a, again);
            sandbox.afterGame = first;
            if (!repeated || !sameReturn || !differences(sandbox).empty()) {
                detail = "not comparable for real: the game's own code gives different results from the same start";
                return Verdict::Fault;
            }
        }
        for (const std::string& part : {returned, memory, calls})
            if (!part.empty()) detail += (detail.empty() ? "" : "; ") + part;
        return Verdict::Different;
    }});
}

// Registers a rewritten function that takes one number and returns one (no object): compared on generated values.
template <uint32_t Address, class R, class A>
void addStatic(const char* name, Function<Address, R(A)> game, R (*rewrite)(A)) {
    registerTransparent(Address);
    add({name, [=](Rng& rng, std::string& detail, bool mocked) -> Verdict {
        if (mocked) { detail = "it calls nothing"; return Verdict::Fault; }
        Sandbox sandbox;
        A value = generate<A>(rng, sandbox, 0, 0);
        R a = game.original(value), b = rewrite(value);
        if (same(a, b)) return Verdict::Same;
        detail = "for " + show(value) + ": returned " + show(a) + " in the game, " + show(b) + " in the rewrite";
        return Verdict::Different;
    }});
}

// Registers a rewritten method. Parameters can be numbers or pointers (an artificial object).
template <uint32_t Address, class R, class C, class... A>
void addMethod(const char* name, uint32_t vtable, int slot, Function<Address, R(C*, A...)> game, R (C::*rewrite)(A...), int base = 0) {
    if constexpr (!(canBeMade<A> && ...)) addUntested(name);
    else addCase<Address, R, C, A...>(name, vtable, slot, 0, (std::is_pointer_v<A> || ...),
        // a method of a second base class gets a pointer to that base, `base` bytes into the object
        [=](Sandbox&, C* object, A... x) { return game.original(reinterpret_cast<C*>(reinterpret_cast<uint8_t*>(object) + base), x...); },
        [=](Sandbox&, C* object, A... x) { return (object->*rewrite)(x...); });
}

// Registers a rewritten function that belongs to a class but has no object, and whose first argument is not one either (a 64-bit number).
template <class C, uint32_t Address, class R, class... A>
void addFree(const char* name, uint32_t vtable, Function<Address, R(A...)> game, R (*rewrite)(A...)) {
    if constexpr (!(canBeMade<A> && ...)) addUntested(name);
    else addCase<Address, R, C, A...>(name, vtable, -1, 0, (std::is_pointer_v<A> || ...),
        [=](Sandbox&, C*, A... x) { return game.original(x...); },
        [=](Sandbox&, C*, A... x) { return rewrite(x...); });
}

// The place for a result, as the method declares it: a pointer or the address as a number.
template <class P> P resultPlace(const Sandbox& sandbox, int copy) {
    const uint32_t address = argumentObject(sandbox, copy, 0);
    if constexpr (std::is_pointer_v<P>) return fromAddress<std::remove_pointer_t<P>>(address);
    else return address;
}

// The same for a method that returns a structure through a pointer the game passes before the object.
template <uint32_t Address, class R, class P0, class C, class... A> requires (!std::is_same_v<P0, C*>)
void addMethod(const char* name, uint32_t vtable, int slot, Function<Address, R(P0, C*, A...)> game, R (C::*rewrite)(P0, A...), int base = 0) {
    if constexpr (!(std::is_pointer_v<P0> || std::is_same_v<P0, uint32_t>) || !(canBeMade<A> && ...)) addUntested(name);
    else addCase<Address, R, C, A...>(name, vtable, slot, 1, true,
        [=](Sandbox& s, C* object, A... x) { return game.original(resultPlace<P0>(s, 0), reinterpret_cast<C*>(reinterpret_cast<uint8_t*>(object) + base), x...); },
        [=](Sandbox& s, C* object, A... x) { return (object->*rewrite)(resultPlace<P0>(s, 1), x...); });
}

} // namespace mcx::harness
