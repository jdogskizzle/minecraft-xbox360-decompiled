// XAM (system software) imports: video mode, launch data, users.
#include "guest.h"
#include "objects.h"
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <set>
#include <string>
#include <algorithm>
#include <vector>

using namespace mcx;

namespace { constexpr uint32_t ERROR_NOT_FOUND = 0x490, ERROR_NO_SUCH_USER = 0x525; }

// XGetVideoMode(XVIDEO_MODE*): 1280x720, widescreen HD at 60 Hz
MCX_IMPORT(XGetVideoMode) {
    uint32_t m = ctx.r3.u32;
    store32(m + 0x00, 1280); store32(m + 0x04, 720); store32(m + 0x08, 0); store32(m + 0x0C, 1);
    store32(m + 0x10, 1); float hz = 60.0f; uint32_t bits; __builtin_memcpy(&bits, &hz, 4);
    store32(m + 0x14, bits); store32(m + 0x18, 1);
}

MCX_IMPORT(XamLoaderGetLaunchDataSize) { store32(ctx.r3.u32, 0); ctx.r3.u64 = ERROR_NOT_FOUND; }
MCX_IMPORT(XamLoaderGetLaunchData) { ctx.r3.u64 = ERROR_NOT_FOUND; }


namespace {
std::string wideString(uint32_t a) {
    std::string s;
    if (a) for (uint16_t c; (c = load16(a)) != 0; a += 2) s += c < 0x80 ? char(c) : '?';
    return s;
}
} // namespace

// XamShowMessageBoxUI(user, title*, text*, buttonCount, buttons**, focus, flags, result*, overlapped*)
// No system UI yet: log it and answer with the first button.
MCX_IMPORT(XamShowMessageBoxUI) {
    log("message box \"%s\": %s", wideString(ctx.r4.u32).c_str(), wideString(ctx.r5.u32).c_str());
    for (uint32_t i = 0; i < ctx.r6.u32 && i < 3; i++) log("  button %u: %s", i, wideString(load32(ctx.r7.u32 + i * 4)).c_str());
    uint32_t result = ctx.r10.u32, overlapped = load32(ctx.r1.u32 + 0x54);
    if (result) store32(result, 0);
    ctx.r3.u64 = completeOverlapped(overlapped, 0);
}

// XamLoaderLaunchTitle(path, flags): relaunching is not supported; log and exit.
MCX_IMPORT(XamLoaderLaunchTitle) {
    log("title asked to launch \"%s\" (flags 0x%X); exiting", ctx.r3.u32 ? ptr<char>(ctx.r3.u32) : "", ctx.r4.u32);
    std::fflush(stderr); std::_Exit(0);
}

MCX_IMPORT(XamGetLocaleEx) { ctx.r3.u64 = 36; }                          // XC_LOCALE_UNITED_STATES

// ---- system notifications: listeners exist, but no notifications are delivered yet ----
// Each listener gets "sign-in changed" (player 1 signed in) once, as the console sends it when
// a profile signs in; nothing else is delivered yet. The listener's event is signalled while
// it has notifications pending.
namespace {
constexpr uint32_t XN_SYS_SIGNINCHANGED = 0x0000000A;
struct Listener : Event {
    std::vector<std::pair<uint32_t, uint32_t>> pending;      // id, parameter
    Listener() : Event(true, true) { pending.push_back({XN_SYS_SIGNINCHANGED, 1}); }
};
}
// XamNotifyCreateListener(areas, ...) -> handle
MCX_IMPORT(XamNotifyCreateListener) { ctx.r3.u64 = newHandle(std::make_shared<Listener>()); }
// XNotifyGetNext(handle, matchId, id*, param*) -> TRUE if a notification was returned
MCX_IMPORT(XNotifyGetNext) {
    auto l = handleAs<Listener>(ctx.r3.u32);
    uint32_t match = ctx.r4.u32, idOut = ctx.r5.u32, paramOut = ctx.r6.u32;
    ctx.r3.u64 = 0;
    if (!l) return;
    std::lock_guard g(waitLock);
    for (size_t i = 0; i < l->pending.size(); i++) {
        auto [id, param] = l->pending[i];
        if (match && match != id) continue;
        if (idOut) store32(idOut, id);
        if (paramOut) store32(paramOut, param);
        l->pending.erase(l->pending.begin() + i);
        l->state = !l->pending.empty();
        ctx.r3.u64 = 1;
        return;
    }
}
MCX_IMPORT(XNotifyPositionUI) {}
MCX_IMPORT(XamGetSystemVersion) { ctx.r3.u64 = 0x20446700; }          // 2.0.17559.0, the final dashboard

// ---- XAM messages (requests to system services such as voice chat) ----
// Each distinct (app, message) is logged once; every request completes at once with success.
namespace {
void logMessage(const char* how, uint32_t app, uint32_t msg) {
    static std::mutex m; static std::set<uint64_t> seen;
    std::lock_guard g(m);
    if (seen.insert(uint64_t(app) << 32 | msg).second) log("%s: app 0x%08X message 0x%08X (completed with success)", how, app, msg);
}
} // namespace
// XMsgStartIORequest(app, message, overlapped*, buffer, size)
MCX_IMPORT(XMsgStartIORequest) { logMessage("XMsgStartIORequest", ctx.r3.u32, ctx.r4.u32); ctx.r3.u64 = completeOverlapped(ctx.r5.u32, 0); }
// XMsgInProcessCall(app, message, param1, param2)
MCX_IMPORT(XMsgInProcessCall) { logMessage("XMsgInProcessCall", ctx.r3.u32, ctx.r4.u32); ctx.r3.u64 = 0; }
MCX_IMPORT(XMsgCancelIORequest) { ctx.r3.u64 = 0; }

// ---- profile settings ----
// XamUserReadProfileSettings(titleId, userIndex, xuidCount, xuids*, settingCount, settingIds*,
//                            size*, results*, overlapped* (on the stack))
// Results: { u32 count, u32 settings* } then count XUSER_PROFILE_SETTING (0x28 bytes each:
// source, user index/xuid at +8, setting id at +0x10, data type at +0x18, value at +0x20).
// No profile is signed in: every setting comes back as its default (zero) value.
MCX_IMPORT(XamUserReadProfileSettings) {
    uint32_t xuidCount = ctx.r5.u32, count = ctx.r7.u32, ids = ctx.r8.u32, sizePtr = ctx.r9.u32,
             results = ctx.r10.u32, overlapped = load32(ctx.r1.u32 + 0x54);
    uint32_t entries = count * (xuidCount ? xuidCount : 1), needed = 8 + entries * 0x28;
    constexpr uint32_t ERROR_INSUFFICIENT_BUFFER = 0x7A, XSOURCE_DEFAULT = 1;
    if (!results || load32(sizePtr) < needed) {
        store32(sizePtr, needed);
        ctx.r3.u64 = ERROR_INSUFFICIENT_BUFFER;
        return;
    }
    std::memset(ptr(results), 0, needed);
    store32(results, entries); store32(results + 4, results + 8);
    for (uint32_t i = 0; i < entries; i++) {
        uint32_t s = results + 8 + i * 0x28, id = load32(ids + (i % count) * 4);
        store32(s, XSOURCE_DEFAULT);
        store32(s + 8, ctx.r4.u32);
        store32(s + 0x10, id);
        store8(s + 0x18, uint8_t((id >> 28) & 0xF));        // the setting id carries its data type
    }
    ctx.r3.u64 = completeOverlapped(overlapped, 0);
}

// XamContentGetLicenseMask(mask*, overlapped*): the title is fully licensed
MCX_IMPORT(XamContentGetLicenseMask) {
    if (ctx.r3.u32) store32(ctx.r3.u32, 0xFFFFFFFF);
    ctx.r3.u64 = completeOverlapped(ctx.r4.u32, 0);
}

// ---- the local profile: player 1 is signed in locally (offline), the others are not ----
namespace {
constexpr uint64_t LOCAL_XUID = 0xE000000000000001ull;     // offline profiles have 0xE... XUIDs
constexpr uint32_t SIGNED_IN_LOCALLY = 1;
std::string profileName() {
    const char* n = getenv("MCX_PROFILE_NAME");
    std::string s = n && *n ? n : "Player";
    return s.substr(0, 15);
}
}

MCX_IMPORT(XamUserGetSigninState) { ctx.r3.u64 = ctx.r3.u32 == 0 ? SIGNED_IN_LOCALLY : 0; }

// XamUserGetSigninInfo(user, flags, info*): xuid, flags, state, guest number, sponsor, name[16]
MCX_IMPORT(XamUserGetSigninInfo) {
    if (ctx.r3.u32 != 0) { ctx.r3.u64 = ERROR_NO_SUCH_USER; return; }
    uint32_t info = ctx.r5.u32;
    std::memset(ptr(info), 0, 40);
    store64(info, LOCAL_XUID);
    store32(info + 12, SIGNED_IN_LOCALLY);
    std::string n = profileName();
    std::memcpy(ptr(info + 24), n.c_str(), n.size());
    ctx.r3.u64 = 0;
}

// XamUserGetXUID(user, type mask, xuid*)
MCX_IMPORT(XamUserGetXUID) {
    if (ctx.r3.u32 != 0) { ctx.r3.u64 = ERROR_NO_SUCH_USER; return; }
    store64(ctx.r5.u32, LOCAL_XUID);
    ctx.r3.u64 = 0;
}

// XamUserGetName(user, buffer, size)
MCX_IMPORT(XamUserGetName) {
    if (ctx.r3.u32 != 0) { ctx.r3.u64 = ERROR_NO_SUCH_USER; return; }
    std::string n = profileName();
    uint32_t size = ctx.r5.u32;
    if (size) { std::memset(ptr(ctx.r4.u32), 0, size); std::memcpy(ptr(ctx.r4.u32), n.c_str(), std::min<size_t>(n.size(), size - 1)); }
    ctx.r3.u64 = 0;
}

// XamUserCheckPrivilege(user, privilege, result*): everything allowed
MCX_IMPORT(XamUserCheckPrivilege) { store32(ctx.r5.u32, 1); ctx.r3.u64 = 0; }
// XamUserAreUsersFriends(user, xuids*, count, result*, overlapped*): no friends
MCX_IMPORT(XamUserAreUsersFriends) { if (ctx.r6.u32) store32(ctx.r6.u32, 0); ctx.r3.u64 = completeOverlapped(ctx.r7.u32, 0); }
// XamUserWriteProfileSettings(title, user, count, settings*, overlapped*): accepted (not stored yet)
MCX_IMPORT(XamUserWriteProfileSettings) { ctx.r3.u64 = completeOverlapped(ctx.r7.u32, 0); }
// XamShowSigninUI(users, flags): player 1 is already signed in
MCX_IMPORT(XamShowSigninUI) { log("sign-in UI requested: player 1 is signed in locally"); ctx.r3.u64 = 0; }
