// Differential test harness: runs the game's original code and a rewritten method on identical
// copies of an object, with the same arguments, and compares the return value and every byte
// either one wrote. Nothing but the game's start-up runs: no world, no renderer.
//
// The generated glue registers every rewritten method here (tools/bind/bind.py).
// Run it with MCX_HARNESS=<runs per method>; see runtime/harness.cpp for the environment variables.
#pragma once
#include <mcx/sdk.h>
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
    ~Sandbox();
};
void between(Sandbox& sandbox);        // keeps what the game's code left, and restores the memory it started from
bool prepare(Sandbox& sandbox, uint32_t vtable, Rng& rng);
uint32_t argumentObject(const Sandbox& sandbox, int copy);   // an artificial object for a pointer argument (one per copy)
// The first difference between the two copies' memory ("" when identical)
std::string differences(const Sandbox& sandbox);
// Runs f; false if it faulted (the game's code was given an object too artificial for it)
bool guarded(const std::function<void()>& f);
std::string where();                       // the address of the last fault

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
void registerTransparent(uint32_t address);                  // a rewritten method: runs for real even when mocking
std::string compareCalls(const MockRun& game, const MockRun& rewrite);
void add(Case c);
void requireInitialised(uint32_t address);   // a global the game fills in later (a pointer): the harness waits for it
void declareData(uint32_t accessorGlobal, uint32_t itemVtable, bool flag);   // a synched value and the game's item class for its type
void noopFunction(uint32_t address);       // a game function that does nothing (the fixtures' notification slot)

template <class T> T generate(Rng& rng, const Sandbox& sandbox, int copy) {
    if constexpr (std::is_pointer_v<T>) return fromAddress<std::remove_pointer_t<T>>(argumentObject(sandbox, copy));
    else if constexpr (std::is_same_v<T, bool>) return rng.next() & 1;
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
            default: return T(rng.next());
        }
    }
}

template <class R> bool same(const R& a, const R& b) { return std::memcmp(&a, &b, sizeof(R)) == 0; }
template <class R> std::string show(const R& v) {
    if constexpr (std::is_pointer_v<R>) return "address " + std::to_string(uint32_t(reinterpret_cast<const uint8_t*>(v) - g_base));
    else if constexpr (std::is_arithmetic_v<R>) return std::to_string(v);
    else return "a value";
}

// Registers a rewritten method. Parameters can be numbers or pointers (an artificial object).
template <uint32_t Address, class R, class C, class... A>
void addMethod(const char* name, uint32_t vtable, int slot, Function<Address, R(C*, A...)> game, R (C::*rewrite)(A...)) {
    if constexpr (!((std::is_arithmetic_v<A> || std::is_pointer_v<A>) && ...)) return;
    else {
    registerTransparent(Address);
    add({name, [=](Rng& rng, std::string& detail, bool mocked) -> Verdict {
        // With a pointer argument the game's own callees would run on an artificial object and read uninitialised
        // memory, so two runs of the same code need not agree: only the mocked pass is meaningful.
        if (!mocked && (std::is_pointer_v<A> || ...)) { detail = "not run for real: it takes a pointer argument"; return Verdict::Fault; }
        Sandbox sandbox;
        if (!prepare(sandbox, vtable, rng)) return Verdict::Fault;
        Rng forGame = rng, forRewrite = rng;
        std::tuple<A...> gameArgs{generate<A>(forGame, sandbox, 0)...}, rewriteArgs{generate<A>(forRewrite, sandbox, 1)...};
        rng = forGame;
        uint64_t mockSeed = rng.next() * 2654435761ull + 1;
        MockRun gameCalls(Address, false, sandbox, 0, mockSeed), rewriteCalls(0, true, sandbox, 1, mockSeed);
        struct Switch { MockRun& r; bool active; Switch(MockRun& r, bool a) : r(r), active(a) { if (active) r.on(); } ~Switch() { if (active) r.off(); } };
        C* original = fromAddress<C>(sandbox.object[0]);
        C* rewritten = fromAddress<C>(sandbox.object[1]);
        bool ok;
        std::string returned;
        std::conditional_t<std::is_void_v<R>, int, R> a{}, b{};
        if constexpr (std::is_void_v<R>) {
            ok = guarded([&] { Switch s(gameCalls, mocked); std::apply([&](A... x) { game.original(original, x...); }, gameArgs); });
            if (!ok) { detail = "the game's code faulted at " + where(); return Verdict::Fault; }
            between(sandbox);
            ok = guarded([&] { Switch s(rewriteCalls, mocked); abi::OverrideScope scope(slot >= 0 ? rewritten : nullptr, slot); std::apply([&](A... x) { (rewritten->*rewrite)(x...); }, rewriteArgs); });
        } else {
            ok = guarded([&] { Switch s(gameCalls, mocked); a = std::apply([&](A... x) { return game.original(original, x...); }, gameArgs); });
            if (!ok) { detail = "the game's code faulted at " + where(); return Verdict::Fault; }
            between(sandbox);
            ok = guarded([&] { Switch s(rewriteCalls, mocked); abi::OverrideScope scope(slot >= 0 ? rewritten : nullptr, slot); b = std::apply([&](A... x) { return (rewritten->*rewrite)(x...); }, rewriteArgs); });
            if (ok && !same(a, b)) returned = "returned " + show(a) + " in the game, " + show(b) + " in the rewrite";
        }
        if (!ok) { detail = "the rewrite faulted at " + where(); return Verdict::Fault; }
        std::string memory = differences(sandbox);
        std::string calls = mocked ? compareCalls(gameCalls, rewriteCalls) : "";
        if (returned.empty() && memory.empty() && calls.empty()) return Verdict::Same;
        for (const std::string& part : {returned, memory, calls})
            if (!part.empty()) detail += (detail.empty() ? "" : "; ") + part;
        return Verdict::Different;
    }});
    }
}

} // namespace mcx::harness
