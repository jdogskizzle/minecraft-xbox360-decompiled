// The game's std::wstring (MSVC layout: 16 bytes of characters or a pointer to them, then
// size and capacity).
#pragma once
#include <mcx/sdk.h>
#include <mcx/gen/symbols.h>

namespace mcx::game {

struct WString {
    static constexpr uint32_t SIZE = 32;          // bytes to reserve for one
    MCX_FIELD(uint32_t, size, 0x10)
    MCX_FIELD(uint32_t, capacity, 0x14)

    const be<uint16_t>* data() {
        return capacity() > 7 ? reinterpret_cast<ptr32<be<uint16_t>>*>(this)->get() : reinterpret_cast<be<uint16_t>*>(this);
    }
    // the characters as ASCII (others become '?')
    std::string text() {
        std::string out;
        const be<uint16_t>* c = data();
        for (uint32_t i = 0; i < size(); i++) out += uint16_t(c[i]) < 128 ? char(uint16_t(c[i])) : '?';
        return out;
    }

    // wstring(const wchar_t*)
    static inline constexpr Function<MCX_ADDRESS(MCX_ADDR_std_wstring_wstring), void(WString*, const be<uint16_t>*)> construct{};
    // _Tidy(built, new size): frees the characters of a built string
    static inline constexpr Function<MCX_ADDRESS(MCX_ADDR_std_wstring__Tidy), void(WString*, bool, uint32_t)> tidy{};
};

// A temporary wstring to pass to game functions, made from an ASCII string.
class TempString {
public:
    explicit TempString(const char* text) : space(WString::SIZE) {
        size_t length = std::strlen(text);
        StackSpace characters(uint32_t(length + 1) * 2);
        auto* wide = static_cast<be<uint16_t>*>(characters.get());
        for (size_t i = 0; i < length; i++) wide[i] = uint16_t(uint8_t(text[i]));
        WString::construct(get(), wide);
    }
    ~TempString() { WString::tidy(get(), true, 0); }
    WString* get() const { return static_cast<WString*>(space.get()); }

private:
    StackSpace space;
};

} // namespace mcx::game
