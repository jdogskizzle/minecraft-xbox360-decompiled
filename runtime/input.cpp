// Controller input: SDL gamepads (and a keyboard fallback) as the console's XInput state for
// player 1. The host's main thread pumps SDL events (pumpEvents); the game reads the state
// through XamInputGetState.
#include "guest.h"
#include <SDL3/SDL.h>
#include <atomic>
#include <chrono>
#include <sstream>
#include <string>
#include <vector>
#include <cstdlib>
#include <cstring>
#include <mutex>

using namespace mcx;

namespace {

struct PadState { uint16_t buttons = 0; uint8_t lt = 0, rt = 0; int16_t lx = 0, ly = 0, rx = 0, ry = 0; };
std::mutex stateLock;
PadState state;
uint32_t packet = 0;
SDL_Gamepad* pad;

// XINPUT_GAMEPAD button bits
constexpr uint16_t DPAD_UP = 0x1, DPAD_DOWN = 0x2, DPAD_LEFT = 0x4, DPAD_RIGHT = 0x8, START = 0x10, BACK = 0x20,
                   LTHUMB = 0x40, RTHUMB = 0x80, LB = 0x100, RB = 0x200, A = 0x1000, B = 0x2000, X = 0x4000, Y = 0x8000;
constexpr uint32_t ERROR_DEVICE_NOT_CONNECTED = 0x48F, ERROR_EMPTY = 0x10D2;

int16_t axis(SDL_GamepadAxis a, bool invert) {
    int v = SDL_GetGamepadAxis(pad, a);
    if (invert) v = -v - 1;                                    // SDL: down is positive; XInput: up is
    return int16_t(v < -32768 ? -32768 : v > 32767 ? 32767 : v);
}

PadState read() {
    PadState s;
    if (pad) {
        struct { SDL_GamepadButton b; uint16_t bit; } map[] = {
            {SDL_GAMEPAD_BUTTON_DPAD_UP, DPAD_UP}, {SDL_GAMEPAD_BUTTON_DPAD_DOWN, DPAD_DOWN},
            {SDL_GAMEPAD_BUTTON_DPAD_LEFT, DPAD_LEFT}, {SDL_GAMEPAD_BUTTON_DPAD_RIGHT, DPAD_RIGHT},
            {SDL_GAMEPAD_BUTTON_START, START}, {SDL_GAMEPAD_BUTTON_BACK, BACK},
            {SDL_GAMEPAD_BUTTON_LEFT_STICK, LTHUMB}, {SDL_GAMEPAD_BUTTON_RIGHT_STICK, RTHUMB},
            {SDL_GAMEPAD_BUTTON_LEFT_SHOULDER, LB}, {SDL_GAMEPAD_BUTTON_RIGHT_SHOULDER, RB},
            {SDL_GAMEPAD_BUTTON_SOUTH, A}, {SDL_GAMEPAD_BUTTON_EAST, B},
            {SDL_GAMEPAD_BUTTON_WEST, X}, {SDL_GAMEPAD_BUTTON_NORTH, Y},
        };
        for (auto& m : map) if (SDL_GetGamepadButton(pad, m.b)) s.buttons |= m.bit;
        s.lt = uint8_t(SDL_GetGamepadAxis(pad, SDL_GAMEPAD_AXIS_LEFT_TRIGGER) >> 7);
        s.rt = uint8_t(SDL_GetGamepadAxis(pad, SDL_GAMEPAD_AXIS_RIGHT_TRIGGER) >> 7);
        s.lx = axis(SDL_GAMEPAD_AXIS_LEFTX, false); s.ly = axis(SDL_GAMEPAD_AXIS_LEFTY, true);
        s.rx = axis(SDL_GAMEPAD_AXIS_RIGHTX, false); s.ry = axis(SDL_GAMEPAD_AXIS_RIGHTY, true);
    }
    // keyboard fallback
    const bool* k = SDL_GetKeyboardState(nullptr);
    struct { SDL_Scancode key; uint16_t bit; } keys[] = {
        {SDL_SCANCODE_UP, DPAD_UP}, {SDL_SCANCODE_DOWN, DPAD_DOWN}, {SDL_SCANCODE_LEFT, DPAD_LEFT},
        {SDL_SCANCODE_RIGHT, DPAD_RIGHT}, {SDL_SCANCODE_RETURN, A}, {SDL_SCANCODE_ESCAPE, B},
        {SDL_SCANCODE_X, X}, {SDL_SCANCODE_Y, Y}, {SDL_SCANCODE_SPACE, START}, {SDL_SCANCODE_TAB, BACK},
    };
    for (auto& m : keys) if (k[m.key]) s.buttons |= m.bit;
    if (k[SDL_SCANCODE_W]) s.ly = 32767;
    if (k[SDL_SCANCODE_S]) s.ly = -32768;
    if (k[SDL_SCANCODE_A]) s.lx = -32768;
    if (k[SDL_SCANCODE_D]) s.lx = 32767;
    return s;
}

// pseudo-button codes for stick moves: STICK + 2 * axis (lx, ly, rx, ry) + (negative ? 1 : 0)
constexpr uint32_t STICK = 0x10000;
constexpr uint32_t TRIGGER = 0x20000;   // TRIGGER + 0: left, + 1: right
std::vector<std::pair<double, uint32_t>> parseScript(const char* text) {
    static const std::pair<const char*, uint32_t> names[] = {
        {"lt", TRIGGER}, {"rt", TRIGGER + 1}, {"lsright", STICK}, {"lsleft", STICK + 1}, {"lsup", STICK + 2}, {"lsdown", STICK + 3},
        {"rsright", STICK + 4}, {"rsleft", STICK + 5}, {"rsup", STICK + 6}, {"rsdown", STICK + 7},
        {"a", A}, {"b", B}, {"x", X}, {"y", Y}, {"up", DPAD_UP}, {"down", DPAD_DOWN}, {"left", DPAD_LEFT},
        {"right", DPAD_RIGHT}, {"start", START}, {"back", BACK}, {"lb", LB}, {"rb", RB}};
    std::vector<std::pair<double, uint32_t>> out;
    std::istringstream in(text ? text : "");
    for (std::string item; std::getline(in, item, ',');) {
        auto colon = item.find(':');
        if (colon == std::string::npos) continue;
        std::string name = item.substr(colon + 1);
        for (auto& [n, bit] : names) if (name == n) out.push_back({atof(item.c_str()), bit});
    }
    return out;
}

} // namespace

namespace mcx {
// Runs on the host's main thread in windowed mode: window events, gamepads, quitting.
void pumpEvents() {
    SDL_Event e;
    while (SDL_PollEvent(&e)) {
        if (e.type == SDL_EVENT_QUIT) { log("window closed"); std::fflush(stderr); std::_Exit(0); }
        if (e.type == SDL_EVENT_GAMEPAD_ADDED && !pad) {
            pad = SDL_OpenGamepad(e.gdevice.which);
            if (pad) log("gamepad: %s", SDL_GetGamepadName(pad));
        }
        if (e.type == SDL_EVENT_GAMEPAD_REMOVED && pad && SDL_GetGamepadID(pad) == e.gdevice.which) {
            SDL_CloseGamepad(pad); pad = nullptr; log("gamepad removed");
        }
    }
    PadState s = read();
    std::lock_guard g(stateLock);
    if (std::memcmp(&s, &state, sizeof s)) { state = s; packet++; }
}
} // namespace mcx

// XamInputGetState(user, flags, XINPUT_STATE*): player 1 only
MCX_IMPORT(XamInputGetState) {
    if (ctx.r3.u32 != 0) { ctx.r3.u64 = ERROR_DEVICE_NOT_CONNECTED; return; }
    uint32_t out = ctx.r5.u32;
    std::lock_guard g(stateLock);
    // MCX_AUTO_INPUT (testing, headless): "seconds:button,..." presses each button for a quarter
    // second at that time after the first poll, e.g. "20:a,25:down,27:a"
    static const auto script = parseScript(getenv("MCX_AUTO_INPUT"));
    if (!script.empty()) {
        static const auto start = std::chrono::steady_clock::now();
        double t = std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count();
        uint16_t b = 0;
        int16_t lx = 0, ly = 0, rx = 0, ry = 0;
        uint8_t lt = 0, rt = 0;
        for (auto& [at, bit] : script) {
            // stick moves ("ls..", "rs..") are held for a second
            if (bit >= TRIGGER) {       // triggers are held for two seconds (breaking blocks)
                if (t >= at && t < at + 2.0) (bit == TRIGGER ? lt : rt) = 255;
            } else if (bit >= STICK && t >= at && t < at + 1.0) {
                int16_t* axis[4] = {&lx, &ly, &rx, &ry};
                int code = bit - STICK;
                *axis[code / 2] = (code & 1) ? -32767 : 32767;
            } else if (bit < STICK && t >= at && t < at + 0.25) b |= bit;
        }
        if (b != state.buttons || lx != state.lx || ly != state.ly || rx != state.rx || ry != state.ry || lt != state.lt || rt != state.rt) {
            state.lt = lt; state.rt = rt;
            state.buttons = b; state.lx = lx; state.ly = ly; state.rx = rx; state.ry = ry; packet++;
        }
    }
    store32(out, packet);
    store16(out + 4, state.buttons); store8(out + 6, state.lt); store8(out + 7, state.rt);
    store16(out + 8, uint16_t(state.lx)); store16(out + 10, uint16_t(state.ly));
    store16(out + 12, uint16_t(state.rx)); store16(out + 14, uint16_t(state.ry));
    ctx.r3.u64 = 0;
}

// XamInputGetKeystrokeEx(user*, flags, keystroke*): no text input yet
MCX_IMPORT(XamInputGetKeystrokeEx) { ctx.r3.u64 = ERROR_EMPTY; }
