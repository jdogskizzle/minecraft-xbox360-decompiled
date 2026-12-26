// The modding SDK: write game features as ordinary C++ against typed game objects.
//
//   - Game objects are overlays on the game's own memory: `creeper->maxSwell() = 60;`
//   - Game functions are called like C++ functions: `game::Block::getId(block)`
//   - A mod replaces a game function with MCX_OVERRIDE, and can call the original
//
// This header is the PC implementation (the game statically recompiled, guest memory
// big-endian, guest pointers 32-bit). Mod code uses only the names declared here, so that a
// console implementation can provide the same names over native code.
#pragma once
#include <ppc_recomp_shared.h>
#include <atomic>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <string>
#include <type_traits>

namespace mcx {

extern uint8_t* g_base;                    // guest memory (runtime/)

// ---- values in game memory ----
template <class T> T fromGame(T v) {
    if constexpr (sizeof(T) == 1) return v;
    else {
        using U = std::conditional_t<sizeof(T) == 2, uint16_t, std::conditional_t<sizeof(T) == 4, uint32_t, uint64_t>>;
        U u; std::memcpy(&u, &v, sizeof v);
        if constexpr (sizeof(T) == 2) u = __builtin_bswap16(u);
        else if constexpr (sizeof(T) == 4) u = __builtin_bswap32(u);
        else u = __builtin_bswap64(u);
        std::memcpy(&v, &u, sizeof v);
        return v;
    }
}

// A number as the game stores it (big-endian). Reads and writes convert.
template <class T> struct be {
    T raw;
    operator T() const { return fromGame(raw); }
    be& operator=(T v) { raw = fromGame(v); return *this; }
    be& operator=(const be& o) = default;
    be& operator+=(T v) { return *this = T(*this) + v; }
    be& operator-=(T v) { return *this = T(*this) - v; }
    be& operator*=(T v) { return *this = T(*this) * v; }
};

// Game address <-> host pointer (null stays null).
template <class T> T* fromAddress(uint32_t a) { return a ? reinterpret_cast<T*>(g_base + a) : nullptr; }
template <class T> T& at(uint32_t a) { return *reinterpret_cast<T*>(g_base + a); }       // what is at an address; 0 is the game's page 0, not a null reference
inline uint32_t toAddress(const void* p) { return p ? uint32_t(static_cast<const uint8_t*>(p) - g_base) : 0; }

// A pointer as the game stores it (32-bit, big-endian).
template <class T> struct ptr32 {
    be<uint32_t> address;
    T* get() const { return fromAddress<T>(address); }
    operator T*() const { return get(); }
    T* operator->() const { return get(); }
    ptr32& operator=(T* p) { address = toAddress(p); return *this; }
};

// A field of a game object at a known offset: MCX_FIELD(float, destroyTime, 0x40) gives
// `mcx::be<float>& destroyTime()`.
#define MCX_FIELD(Type, name, offset)                                                        \
    ::mcx::be<Type>& name() { return *reinterpret_cast<::mcx::be<Type>*>(reinterpret_cast<char*>(this) + (offset)); }
#define MCX_POINTER_FIELD(Type, name, offset)                                                \
    ::mcx::ptr32<Type>& name() { return *reinterpret_cast<::mcx::ptr32<Type>*>(reinterpret_cast<char*>(this) + (offset)); }

// ---- calling convention ----
// Every argument takes an integer register slot (r3..r10); floating-point arguments are passed
// in f1, f2, ... and leave their integer slot unused. An integer or pointer after the eighth slot
// is passed on the stack: slot i is the 8 bytes at r1 + 16 + 8 * i of the caller's frame.
} // namespace mcx
namespace mcx { [[noreturn]] void fatal(const char* format, ...); }
namespace mcx {
namespace abi {

PPCContext*& current();                    // the running thread's context inside an override
PPCContext& require();                     // current(), or a fatal error outside one

inline PPCRegister& gpr(PPCContext& c, int i) {
    switch (i) {
    case 0: return c.r3; case 1: return c.r4; case 2: return c.r5; case 3: return c.r6;
    case 4: return c.r7; case 5: return c.r8; case 6: return c.r9; default: return c.r10;
    }
}
inline PPCRegister& fpr(PPCContext& c, int i) {
    switch (i) {
    case 0: return c.f1; case 1: return c.f2; case 2: return c.f3; case 3: return c.f4;
    case 4: return c.f5; case 5: return c.f6; case 6: return c.f7; case 7: return c.f8;
    case 8: return c.f9; case 9: return c.f10; case 10: return c.f11; case 11: return c.f12;
    case 12: return c.f13; default: fatal("more floating point arguments than there are registers for them");
    }
}

// (arguments that find no register; more than 8 places need a frame, which invoke makes)
inline be<uint64_t>& stackSlot(PPCContext& c, int i) { return *reinterpret_cast<be<uint64_t>*>(g_base + c.r1.u32 + 16 + 8 * i); }

struct Slots { int integer = 0, floating = 0, integerSlots = 0; uint8_t width[8] = {}; };   // integerSlots: bit i set when register slot i holds an integer or pointer
// Which integer registers (a bit mask) and how many floating-point registers the last SDK call to the game passed (the test harness compares those).
extern thread_local int lastCallIntegers, lastCallFloats;
extern thread_local uint8_t lastCallWidth[8];     // bytes the call passed in each integer register (1, 2, 4 or 8)
// What the upper halves of the registers that hold a word are filled with in the next call (the test harness: code that looks at them
// takes 64 bits, and a rewrite that says it is given a word is wrong).
extern thread_local uint32_t upperHalves;

// a structure in game layout that the game passes by value and that does not fit in one register
template <class T> constexpr bool byValue = std::is_class_v<T> && sizeof(T) > 8 && sizeof(T) % 8 == 0;
template <class T> void put(PPCContext& c, Slots& s, T v) {
    if constexpr (std::is_floating_point_v<T>) {
        if (s.floating < 13) fpr(c, s.floating++).f64 = v;
        else if constexpr (sizeof(T) == 4) reinterpret_cast<be<float>*>(&stackSlot(c, s.integer))[1] = v;          // no register left: a single is in the slot's second half
        else *reinterpret_cast<be<double>*>(&stackSlot(c, s.integer)) = v;
    }
    else if constexpr (byValue<T>) {              // its words follow each other in the places of the arguments
        be<uint64_t> part[sizeof(T) / 8]; std::memcpy(part, &v, sizeof(T));
        for (const be<uint64_t>& p : part) { if (s.integer >= 8) stackSlot(c, s.integer) = uint64_t(p); else { s.integerSlots |= 1 << s.integer; s.width[s.integer] = 8; gpr(c, s.integer).u64 = uint64_t(p); } s.integer++; }
        return;
    }
    else if constexpr (std::is_class_v<T>) {      // a structure of 8 bytes in game layout (big-endian words), passed by value in one register
        static_assert(sizeof(T) == 8, "only 8-byte structures can be passed by value");
        s.integerSlots |= 1 << s.integer;
        s.width[s.integer] = 8;
        uint64_t raw; std::memcpy(&raw, &v, 8);
        gpr(c, s.integer).u64 = __builtin_bswap64(raw);
    } else if (s.integer >= 8) {
        if constexpr (std::is_pointer_v<T>) stackSlot(c, s.integer) = toAddress(v);
        else if constexpr (std::is_signed_v<T>) stackSlot(c, s.integer) = uint64_t(int64_t(v));
        else stackSlot(c, s.integer) = uint64_t(v);
    } else {
        s.integerSlots |= 1 << s.integer;
        s.width[s.integer] = std::is_pointer_v<T> ? 4 : sizeof(T);
        if constexpr (std::is_pointer_v<T>) gpr(c, s.integer).u64 = toAddress(v);
        else if constexpr (std::is_signed_v<T>) gpr(c, s.integer).u64 = uint64_t(int64_t(v));
        else gpr(c, s.integer).u64 = uint64_t(v);
    }
    s.integer++;
}
// a number still in the game's byte order, as a field access gives it: the number itself is passed
template <class T> void put(PPCContext& c, Slots& s, be<T> v) { put(c, s, T(v)); }
template <class T> T take(PPCContext& c, Slots& s) {
    T v;
    if constexpr (std::is_floating_point_v<T>) {
        if (s.floating < 13) v = T(fpr(c, s.floating++).f64);
        else if constexpr (sizeof(T) == 4) v = reinterpret_cast<be<float>*>(&stackSlot(c, s.integer))[1];
        else v = *reinterpret_cast<be<double>*>(&stackSlot(c, s.integer));
    }
    else if constexpr (byValue<T>) {
        be<uint64_t> part[sizeof(T) / 8];
        for (be<uint64_t>& p : part) { p = s.integer >= 8 ? uint64_t(stackSlot(c, s.integer)) : gpr(c, s.integer).u64; s.integer++; }
        std::memcpy(&v, part, sizeof(T));
        return v;
    }
    else if (s.integer >= 8) {
        uint64_t raw = stackSlot(c, s.integer);
        if constexpr (std::is_pointer_v<T>) v = fromAddress<std::remove_pointer_t<T>>(uint32_t(raw));
        else if constexpr (std::is_same_v<T, bool>) v = uint8_t(raw) != 0;
        else v = T(raw);
    }
    else if constexpr (std::is_pointer_v<T>) v = fromAddress<std::remove_pointer_t<T>>(gpr(c, s.integer).u32);
    else if constexpr (std::is_same_v<T, bool>) v = gpr(c, s.integer).u8 != 0;
    else v = T(gpr(c, s.integer).u64);
    s.integer++;
    return v;
}
template <class R> R result(PPCContext& c) {
    Slots s;
    if constexpr (!std::is_void_v<R>) return take<R>(c, s);
}

template <class R, class... A> R invoke(PPCFunc* function, A... args) {
    static_assert(sizeof...(A) <= 32, "more arguments than any game function takes");
    PPCContext c = require();              // a copy: the caller's registers stay as they are
    if constexpr (sizeof...(A) > 8) {      // a frame for the arguments that go on the stack
        uint32_t frame = (c.r1.u32 - 0x180) & ~15u;
        *reinterpret_cast<be<uint32_t>*>(g_base + frame) = c.r1.u32;
        c.r1.u64 = frame;
    }
    [[maybe_unused]] Slots s;
    (put(c, s, args), ...);
    lastCallIntegers = s.integerSlots; lastCallFloats = s.floating; std::memcpy(lastCallWidth, s.width, 8);
#ifdef MCX_HARNESS_BUILD
    // what the call does not pass is junk: a forgotten argument must not look right because the register still holds it
    constexpr uint32_t junk = 0xBAD00BAD;
    constexpr double junkNumber = -7.77e33;
    for (int i = 0; i < 8; i++) if (!(s.integerSlots >> i & 1)) gpr(c, i).u64 = junk;
    for (int i = s.floating; i < 13; i++) fpr(c, i).f64 = junkNumber;
    if (upperHalves) {
        for (int i = 0; i < 8; i++) if (s.width[i] == 4) gpr(c, i).u64 = uint64_t(upperHalves) << 32 | gpr(c, i).u32;
        upperHalves = 0;
    }
#endif
    function(c, g_base);
    return result<R>(c);
}

} // namespace abi

PPCFunc* gameFunction(uint32_t address);   // includes overrides

// ---- game functions ----
// A game function at a fixed address with a known signature. operator() calls whatever is
// there now (including a mod's override); original() calls the game's own code.
template <uint32_t Address, class Signature> struct Function;
template <uint32_t Address, class R, class... A> struct Function<Address, R(A...)> {
    static constexpr uint32_t address = Address;
    using Return = R;
    static inline PPCFunc* unmodified = nullptr;       // set by MCX_OVERRIDE
    R operator()(A... args) const { return abi::invoke<R>(gameFunction(Address), args...); }
    R original(A... args) const { return abi::invoke<R>(unmodified ? unmodified : gameFunction(Address), args...); }
};

// A virtual call through the object's vtable (slot numbers as in symbols/tu75_vslots.tsv).
template <class R, class T, class... A> R vcall(T* object, int slot, A... args) {
    uint32_t vtable = *reinterpret_cast<be<uint32_t>*>(g_base + toAddress(object));      // a null object reads page 0 too
    uint32_t function = *reinterpret_cast<be<uint32_t>*>(g_base + uint32_t(vtable + slot * 4));   // a guest address, which wraps around at 32 bits
    return abi::invoke<R>(gameFunction(function), object, args...);
}

// The same for an object known by its address.
template <class R, class... A> R vcall(uint32_t object, int slot, A... args) {
    uint32_t vtable = *reinterpret_cast<be<uint32_t>*>(g_base + object);
    uint32_t function = *reinterpret_cast<be<uint32_t>*>(g_base + uint32_t(vtable + slot * 4));
    return abi::invoke<R>(gameFunction(function), object, args...);
}

// The same for a method that returns a structure: the game passes the address of the result before the object.
template <class R, class T, class First, class... A> R vcallResultFirst(T* object, int slot, First first, A... args) {
    uint32_t vtable = *reinterpret_cast<be<uint32_t>*>(g_base + toAddress(object));      // a null object reads page 0 too
    uint32_t function = *reinterpret_cast<be<uint32_t>*>(g_base + uint32_t(vtable + slot * 4));   // a guest address, which wraps around at 32 bits
    return abi::invoke<R>(gameFunction(function), first, object, args...);
}

template <class R, class First, class... A> R vcallResultFirst(uint32_t object, int slot, First first, A... args) {
    uint32_t vtable = *reinterpret_cast<be<uint32_t>*>(g_base + object);
    uint32_t function = *reinterpret_cast<be<uint32_t>*>(g_base + uint32_t(vtable + slot * 4));
    return abi::invoke<R>(gameFunction(function), first, object, args...);
}

// A game function at a fixed address that takes what it is given: pointers and addresses alike.
template <uint32_t Address, class R> struct GameCall {
    static constexpr uint32_t address = Address;
    template <class... A> R operator()(A... args) const { return abi::invoke<R>(gameFunction(Address), args...); }
};

// A global variable of the game holding a pointer to an object (the registries).
template <class T, uint32_t Address> struct Global {
    static constexpr uint32_t address = Address;
    T* get() const { return fromAddress<ptr32<T>>(Address)->get(); }
    operator T*() const { return get(); }
    T* operator->() const { return get(); }
};

// An object that lives at a fixed address in the game (not a pointer to one).
template <class T, uint32_t Address> struct Object {
    static constexpr uint32_t address = Address;
    T* get() const { return fromAddress<T>(Address); }
    operator T*() const { return get(); }
    T* operator->() const { return get(); }
};

// ---- temporaries the game can see ----
// Zeroed space on the game's stack, released when it goes out of scope (last made, first
// released, as ordinary local variables are).
class StackSpace {
public:
    explicit StackSpace(uint32_t size) : context(abi::require()), saved(context.r1.u32) {
        // keep clear of the areas callees use just above and below their caller's frame
        uint32_t sp = (saved - size - 0x100) & ~15u;
        *reinterpret_cast<be<uint32_t>*>(g_base + sp) = saved;
        context.r1.u64 = sp;
        memory = g_base + sp + 0x80;
        std::memset(memory, 0, size);
    }
    ~StackSpace() { context.r1.u64 = saved; }
    StackSpace(const StackSpace&) = delete;
    void* get() const { return memory; }

private:
    PPCContext& context;
    uint32_t saved;
    uint8_t* memory;
};

// ---- mods ----
// A mod is off unless named in MCX_MODS (comma-separated; "all", or "rewrites" for every
// rewritten game class).
class Mod {
public:
    Mod(const char* name, const char* description);
    bool enabled() const { return known(isEnabled, &Mod::findEnabled); }
    // A rewritten game method is first only compared with the game's own code (which still
    // decides); with MCX_MOD_<NAME>_LIVE=1 the rewrite decides.
    bool live() const { return known(isLive, &Mod::findLive); }
    // With MCX_MOD_ALONE=1 a live rewrite is not compared: the game's own code does not run at all. Needed where running
    // both does something twice, such as giving up an argument's reference.
    bool alone() const;
    // A setting from MCX_MOD_<NAME>_<KEY> (upper case), or the given default.
    double option(const char* key, double fallback) const;
    void log(const char* format, ...) const __attribute__((format(printf, 2, 3)));
    const char* const name;
    const char* const description;

private:
    // Every call of a rewritten method asks these, from many threads: the settings are looked up once.
    enum class Answer : int8_t { Unknown, No, Yes };
    bool known(std::atomic<Answer>& answer, bool (Mod::*find)() const) const {
        Answer a = answer.load(std::memory_order_relaxed);
        if (a == Answer::Unknown) { a = (this->*find)() ? Answer::Yes : Answer::No; answer.store(a, std::memory_order_relaxed); }
        return a == Answer::Yes;
    }
    bool findEnabled() const;
    bool findLive() const;
    mutable std::atomic<Answer> isEnabled{Answer::Unknown}, isLive{Answer::Unknown};
};

// Runs after the game has registered its blocks and filled game::Blocks. Any number of mods
// can listen (MCX_OVERRIDE allows only one override per game function).
struct OnBlocksReady {
    OnBlocksReady(const Mod& mod, void (*listener)());
};

// the outcome of comparing a rewritten method's result with the game's, counted per method
void reportCheck(const Mod& mod, const char* what, bool same, const std::string& detail);

namespace abi {
template <class T> std::string show(const T& v) {
    if constexpr (std::is_pointer_v<T>) return "address 0x" + [&] { char b[16]; std::snprintf(b, sizeof b, "%08X", toAddress(v)); return std::string(b); }();
    else if constexpr (std::is_arithmetic_v<T>) return std::to_string(v);
    else return "?";
}
template <class T> T check(const Mod& mod, const char* what, T original, T rewritten) {
    reportCheck(mod, what, original == rewritten, original == rewritten ? "" : "game " + show(original) + ", rewrite " + show(rewritten));
    return mod.live() ? rewritten : original;
}
// While a rewritten virtual method runs on an object, a call to the same method on that object
// is a call to the parent's version (a `Base::method()` super call): it must not dispatch back
// to the override that is running.
struct OverrideScope {
    OverrideScope(const void* object, int slot);
    ~OverrideScope();
};
bool inOverride(const void* object, int slot);

template <class F> struct Override;
template <uint32_t Address, class R, class... A> struct Override<Function<Address, R(A...)>> {
    using Implementation = R (*)(A...);
    static void enter(PPCContext& ctx, Implementation implementation) {
        PPCContext* previous = current();
        current() = &ctx;
        [[maybe_unused]] Slots s;
        // braces: the arguments are read in order
        struct Arguments { std::tuple<A...> values; } args{std::tuple<A...>{take<A>(ctx, s)...}};
        if constexpr (std::is_void_v<R>) std::apply(implementation, args.values);
        else {
            R value = std::apply(implementation, args.values);
            Slots out;
            put(ctx, out, value);
        }
        current() = previous;
    }
};
struct Original { Original(PPCFunc*& slot, PPCFunc* function) { slot = function; } };
} // namespace abi

} // namespace mcx

// Replaces a game function while `mod` is enabled.
//   MCX_OVERRIDE(mod, MCX_ADDR_Blocks_init, game::Blocks_init, ()) { game::Blocks_init.original(); }
// The address must be the function's own (checked at compile time).
#define MCX_OVERRIDE(mod, at, function, parameters) MCX_OVERRIDE_(mod, at, function, parameters)
#define MCX_OVERRIDE_(mod, at, function, parameters)                                              \
    static_assert(decltype(function)::address == 0x##at, "address and function do not match");     \
    static decltype(function)::Return mcx_override_##at parameters;                               \
    extern "C" PPC_FUNC(__imp__sub_##at);                                                         \
    static const ::mcx::abi::Original mcx_original_##at{decltype(function)::unmodified, __imp__sub_##at}; \
    PPC_FUNC(sub_##at) {                                                                          \
        if (!(mod).enabled()) return __imp__sub_##at(ctx, base);                                  \
        ::mcx::abi::Override<std::remove_const_t<decltype(function)>>::enter(ctx, mcx_override_##at); \
    }                                                                                                  \
    static decltype(function)::Return mcx_override_##at parameters

// MCX_CHECK(mod, game's result, rewritten result): see Mod::live. Both are evaluated, unless the rewrite runs alone.
#define MCX_CHECK(mod, original, rewritten) ((mod).alone() ? (rewritten) : ::mcx::abi::check(mod, #rewritten, original, rewritten))

// Logs the first time a rewritten method that changes state runs live.
#define MCX_RAN(mod, what) do { static bool once_; if (!once_) { once_ = true; (mod).log("running the rewrite of %s", what); } } while (0)

// An address from the symbol database as a number: MCX_ADDRESS(MCX_ADDR_Block_getId).
#define MCX_ADDRESS(token) MCX_ADDRESS_(token)
#define MCX_ADDRESS_(token) 0x##token
