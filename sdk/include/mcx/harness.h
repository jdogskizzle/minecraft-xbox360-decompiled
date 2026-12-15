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
#include <string>
#include <tuple>
#include <type_traits>

namespace mcx::harness {

struct Rng {
    uint64_t state;
    uint32_t next() { state = state * 6364136223846793005ull + 1442695040888963407ull; return uint32_t(state >> 33); }
    float real(float lo, float hi) { return lo + (hi - lo) * (next() / 2147483648.0f); }
};

// Two identical copies of one object, each with its own world and synched values (fixtures).
struct Sandbox {
    uint32_t block[2];        // guest address of each copy's memory
    uint32_t object[2];       // the object inside it
    ~Sandbox();
};
bool prepare(Sandbox& sandbox, uint32_t vtable, Rng& rng);
// The first difference between the two copies' memory ("" when identical)
std::string differences(const Sandbox& sandbox);
// Runs f; false if it faulted (the game's code was given an object too artificial for it)
bool guarded(const std::function<void()>& f);
std::string where();                       // the address of the last fault

enum class Verdict { Same, Different, Fault };
struct Case {
    std::string name;
    std::function<Verdict(Rng&, std::string&)> run;
};
void add(Case c);
void requireInitialised(uint32_t address);   // a global the game fills in later (a pointer): the harness waits for it
void declareData(uint32_t accessorGlobal, uint32_t itemVtable);   // a synched value and the game's item class for its type
void noopFunction(uint32_t address);       // a game function that does nothing (the fixtures' notification slot)

template <class T> T generate(Rng& rng) {
    if constexpr (std::is_same_v<T, bool>) return rng.next() & 1;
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

// Registers a rewritten method. Methods with parameters that are not numbers are left out for now.
template <uint32_t Address, class R, class C, class... A>
void addMethod(const char* name, uint32_t vtable, Function<Address, R(C*, A...)> game, R (C::*rewrite)(A...)) {
    if constexpr (!(std::is_arithmetic_v<A> && ...)) return;
    else add({name, [=](Rng& rng, std::string& detail) -> Verdict {
        Sandbox sandbox;
        if (!prepare(sandbox, vtable, rng)) return Verdict::Fault;
        std::tuple<A...> args{generate<A>(rng)...};
        C* original = fromAddress<C>(sandbox.object[0]);
        C* rewritten = fromAddress<C>(sandbox.object[1]);
        bool ok;
        std::string returned;
        std::conditional_t<std::is_void_v<R>, int, R> a{}, b{};
        if constexpr (std::is_void_v<R>) {
            ok = guarded([&] { std::apply([&](A... x) { game.original(original, x...); }, args); });
            if (!ok) { detail = "the game's code faulted at " + where(); return Verdict::Fault; }
            ok = guarded([&] { std::apply([&](A... x) { (rewritten->*rewrite)(x...); }, args); });
        } else {
            ok = guarded([&] { a = std::apply([&](A... x) { return game.original(original, x...); }, args); });
            if (!ok) { detail = "the game's code faulted at " + where(); return Verdict::Fault; }
            ok = guarded([&] { b = std::apply([&](A... x) { return (rewritten->*rewrite)(x...); }, args); });
            if (ok && !same(a, b)) returned = "returned " + show(a) + " in the game, " + show(b) + " in the rewrite";
        }
        if (!ok) { detail = "the rewrite faulted at " + where(); return Verdict::Fault; }
        std::string memory = differences(sandbox);
        if (returned.empty() && memory.empty()) return Verdict::Same;
        detail = returned.empty() ? memory : memory.empty() ? returned : returned + "; " + memory;
        return Verdict::Different;
    }});
}

} // namespace mcx::harness
