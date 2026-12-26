#pragma once
#include "mcx/sdk.h"

// Like MCX_OVERRIDE, for a game function that the PC runtime has replaced itself (its drawing, window and sound): the rewrite is
// what the runtime calls where it wants the game's own behaviour (MCX_GAME_CODE in runtime/guest.h).
#define MCX_OVERRIDE_BEHIND(mod, at, function, parameters)                                        \
    static_assert(decltype(function)::address == 0x##at, "address and function do not match");     \
    static decltype(function)::Return mcx_override_##at parameters;                               \
    extern "C" PPC_FUNC(__imp__sub_##at);                                                         \
    static const ::mcx::abi::Original mcx_original_##at{decltype(function)::unmodified, __imp__sub_##at}; \
    PPC_FUNC(rewritten_##at) {                                                                    \
        if (!(mod).enabled()) return __imp__sub_##at(ctx, base);                                  \
        ::mcx::abi::Override<std::remove_const_t<decltype(function)>>::enter(ctx, mcx_override_##at); \
    }                                                                                              \
    static decltype(function)::Return mcx_override_##at parameters
