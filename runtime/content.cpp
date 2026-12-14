// Saved games and other title content (XamContent*): one storage device, with each content
// package a folder under <user directory>/content, holding the game's files plus ".xcontent"
// (its XCONTENT_DATA record: device, type, display name, file name). A package is mounted as
// "<root name>:" while open.
#include "guest.h"
#include "objects.h"
#include <dirent.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <algorithm>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <string>
#include <vector>

using namespace mcx;

namespace mcx { extern std::string g_userDir; }

namespace {

constexpr uint32_t DEVICE_ID = 1, CONTENT_DATA_SIZE = 0x134, FILE_NAME = 0x108, FILE_NAME_LENGTH = 42;
constexpr uint32_t ERROR_PATH_NOT_FOUND = 3, ERROR_NO_MORE_FILES = 18, ERROR_ALREADY_EXISTS = 183,
                   ERROR_INSUFFICIENT_BUFFER = 122, ERROR_INVALID_HANDLE = 6;

// MCX_TRACE_CONTENT=1: log every content (save storage) call
bool traceContent() { static const bool on = getenv("MCX_TRACE_CONTENT") != nullptr; return on; }

std::string contentRoot() {
    std::string root = g_userDir + "/content";
    mkdir(root.c_str(), 0755);
    return root;
}

// the XCONTENT_DATA's file name, as a safe single folder name
std::string packageName(uint32_t data) {
    std::string n(ptr<char>(data + FILE_NAME), strnlen(ptr<char>(data + FILE_NAME), FILE_NAME_LENGTH));
    for (char& c : n) if (c == '/' || c == '\\' || c == ':') c = '_';
    if (n.empty() || n[0] == '.') n = "_" + n;
    return n;
}
std::string packageDir(uint32_t data) { return contentRoot() + "/" + std::to_string(load32(data + 4)) + "_" + packageName(data); }

bool isDirectory(const std::string& p) { struct stat st; return stat(p.c_str(), &st) == 0 && S_ISDIR(st.st_mode); }

void writeRecord(const std::string& dir, uint32_t data) {
    if (FILE* f = std::fopen((dir + "/.xcontent").c_str(), "wb")) {
        std::fwrite(ptr(data), 1, CONTENT_DATA_SIZE, f);
        std::fclose(f);
    }
}

struct Enumerator : Object {
    std::vector<std::string> records;      // serialised items
    size_t next = 0, perCall = 1, itemSize = CONTENT_DATA_SIZE;
    bool signalled(uint32_t) override { return true; }
};

} // namespace

// XamShowDeviceSelectorUI(user, type, flags, bytes, device id*, overlapped*): the one device
MCX_IMPORT(XamShowDeviceSelectorUI) {
    if (traceContent()) log("content: XamShowDeviceSelectorUI(user %u type %u)", ctx.r3.u32, ctx.r4.u32);
    store32(ctx.r7.u32, DEVICE_ID);
    ctx.r3.u64 = completeOverlapped(ctx.r8.u32, 0);
}

// XamContentGetDeviceState(device, overlapped*)
MCX_IMPORT(XamContentGetDeviceState) {
    if (traceContent()) log("content: XamContentGetDeviceState(device %u)", ctx.r3.u32); ctx.r3.u64 = completeOverlapped(ctx.r4.u32, 0); }

// XamContentGetDeviceData(device, XDEVICE_DATA*): id, type (1: hard drive), total, free, name
MCX_IMPORT(XamContentGetDeviceData) {
    if (traceContent()) log("content: XamContentGetDeviceData(device %u)", ctx.r3.u32);
    uint32_t out = ctx.r4.u32;
    struct statvfs v{};
    uint64_t total = 64ull << 30, free_ = 32ull << 30;
    if (statvfs(contentRoot().c_str(), &v) == 0) { total = uint64_t(v.f_blocks) * v.f_frsize; free_ = uint64_t(v.f_bavail) * v.f_frsize; }
    std::memset(ptr(out), 0, 0x50);
    store32(out, DEVICE_ID); store32(out + 4, 1);
    store64(out + 8, total); store64(out + 16, free_);
    const char* name = "Hard Drive";
    for (int i = 0; name[i]; i++) store16(out + 24 + i * 2, uint16_t(name[i]));
    ctx.r3.u64 = 0;
}

// XamContentCreateEnumerator(user, device, type, flags, items per call, buffer size*, handle*)
MCX_IMPORT(XamContentCreateEnumerator) {
    if (traceContent()) log("content: XamContentCreateEnumerator(user %u device %u type %u flags 0x%X per %u)", ctx.r3.u32, ctx.r4.u32, ctx.r5.u32, ctx.r6.u32, ctx.r7.u32);
    uint32_t type = ctx.r5.u32, perCall = ctx.r7.u32 ? ctx.r7.u32 : 1, sizeOut = ctx.r8.u32, handleOut = ctx.r9.u32;
    auto e = std::make_shared<Enumerator>();
    e->perCall = perCall;
    std::string prefix = std::to_string(type) + "_";
    std::vector<std::string> dirs;
    if (DIR* d = opendir(contentRoot().c_str())) {
        while (dirent* x = readdir(d)) if (std::strncmp(x->d_name, prefix.c_str(), prefix.size()) == 0) dirs.push_back(x->d_name);
        closedir(d);
    }
    std::sort(dirs.begin(), dirs.end());
    for (auto& n : dirs)
        if (FILE* f = std::fopen((contentRoot() + "/" + n + "/.xcontent").c_str(), "rb")) {
            std::string rec(CONTENT_DATA_SIZE, '\0');
            if (std::fread(rec.data(), 1, rec.size(), f) == rec.size()) e->records.push_back(rec);
            std::fclose(f);
        }
    if (sizeOut) store32(sizeOut, perCall * CONTENT_DATA_SIZE);
    store32(handleOut, newHandle(e));
    ctx.r3.u64 = 0;
}

// XamUserCreateAchievementEnumerator(title, user, xuid, flags, first, count, size*, handle*): none
MCX_IMPORT(XamUserCreateAchievementEnumerator) {
    auto e = std::make_shared<Enumerator>();
    if (ctx.r9.u32) store32(ctx.r9.u32, 0x24 * std::max(1u, ctx.r8.u32));
    store32(ctx.r10.u32, newHandle(e));
    ctx.r3.u64 = 0;
}

// XamEnumerate(handle, flags, buffer, size, items returned*, overlapped*)
MCX_IMPORT(XamEnumerate) {
    if (traceContent()) log("content: XamEnumerate(handle 0x%X flags 0x%X size %u overlapped 0x%X)", ctx.r3.u32, ctx.r4.u32, ctx.r6.u32, ctx.r8.u32);
    auto e = handleAs<Enumerator>(ctx.r3.u32);
    uint32_t buffer = ctx.r5.u32, size = ctx.r6.u32, countOut = ctx.r7.u32, overlapped = ctx.r8.u32;
    if (!e) { ctx.r3.u64 = completeOverlapped(overlapped, ERROR_INVALID_HANDLE); return; }
    uint32_t n = 0;
    while (n < e->perCall && e->next < e->records.size() && (n + 1) * e->itemSize <= size) {
        std::memcpy(ptr(buffer + n * uint32_t(e->itemSize)), e->records[e->next].data(), e->itemSize);
        n++; e->next++;
    }
    uint32_t result = n ? 0 : ERROR_NO_MORE_FILES;
    if (countOut) store32(countOut, n);
    ctx.r3.u64 = completeOverlapped(overlapped, result, n);
}

// XamContentCreateEx(user, root name, content data*, flags, disposition*, license*, cache size,
//                    content size, overlapped* (on the stack)). flags & 0xF: 1 create new,
// 2 create always, 3 open existing, 4 open always, 5 truncate existing
MCX_IMPORT(XamContentCreateEx) {
    uint32_t rootName = ctx.r4.u32, data = ctx.r5.u32, mode = ctx.r6.u32 & 0xF, dispositionOut = ctx.r7.u32,
             licenseOut = ctx.r8.u32, overlapped = load32(ctx.r1.u32 + 0x54);
    std::string name = ptr<char>(rootName), dir = packageDir(data);
    bool exists = isDirectory(dir);
    uint32_t result = 0, disposition = exists ? 2 : 1;       // 1 created, 2 opened
    if (mode == 1 && exists) result = ERROR_ALREADY_EXISTS;
    else if ((mode == 3 || mode == 5) && !exists) result = ERROR_PATH_NOT_FOUND;
    else {
        std::error_code ec;
        if (exists && (mode == 2 || mode == 5)) { std::filesystem::remove_all(dir, ec); exists = false; disposition = 1; }
        if (!exists) { mkdir(dir.c_str(), 0755); writeRecord(dir, data); }
        mountPath(name, dir);
    }
    log("content %s \"%s\" as %s: -> %u", mode == 3 ? "open" : "create", packageName(data).c_str(), name.c_str(), result);
    if (dispositionOut) store32(dispositionOut, result ? 0 : disposition);
    if (licenseOut) store32(licenseOut, 0xFFFFFFFF);
    ctx.r3.u64 = completeOverlapped(overlapped, result, result ? 0 : disposition);
}

// XamContentClose(root name, overlapped*)
MCX_IMPORT(XamContentClose) {
    if (traceContent()) log("content: XamContentClose()");
    mountPath(ptr<char>(ctx.r3.u32), "");
    ctx.r3.u64 = completeOverlapped(ctx.r4.u32, 0);
}

// XamContentDelete(user, content data*, overlapped*)
MCX_IMPORT(XamContentDelete) {
    if (traceContent()) log("content: XamContentDelete()");
    std::string dir = packageDir(ctx.r4.u32);
    std::error_code ec;
    uint32_t result = isDirectory(dir) ? 0 : ERROR_PATH_NOT_FOUND;
    if (!result) std::filesystem::remove_all(dir, ec);
    ctx.r3.u64 = completeOverlapped(ctx.r5.u32, result);
}

// XamContentGetCreator(user, content data*, is creator*, xuid*, overlapped*): always the player
MCX_IMPORT(XamContentGetCreator) {
    if (traceContent()) log("content: XamContentGetCreator()");
    if (ctx.r5.u32) store32(ctx.r5.u32, 1);
    if (ctx.r6.u32) store64(ctx.r6.u32, 0xE000000000000001ull);
    ctx.r3.u64 = completeOverlapped(ctx.r7.u32, 0);
}

// XamContentSetThumbnail(user, content data*, image, size, overlapped*)
MCX_IMPORT(XamContentSetThumbnail) {
    if (traceContent()) log("content: XamContentSetThumbnail()");
    std::string dir = packageDir(ctx.r4.u32);
    if (isDirectory(dir))
        if (FILE* f = std::fopen((dir + "/.thumbnail.png").c_str(), "wb")) {
            std::fwrite(ptr(ctx.r5.u32), 1, ctx.r6.u32, f);
            std::fclose(f);
        }
    ctx.r3.u64 = completeOverlapped(ctx.r7.u32, 0);
}

// XamContentGetThumbnail(user, content data*, buffer, size*, overlapped*)
MCX_IMPORT(XamContentGetThumbnail) {
    if (traceContent()) log("content: XamContentGetThumbnail()");
    std::string path = packageDir(ctx.r4.u32) + "/.thumbnail.png", bytes;
    if (FILE* f = std::fopen(path.c_str(), "rb")) {
        char b[4096]; size_t n;
        while ((n = std::fread(b, 1, sizeof b, f)) > 0) bytes.append(b, n);
        std::fclose(f);
    }
    uint32_t buffer = ctx.r5.u32, sizeIo = ctx.r6.u32, result = 0;
    if (bytes.empty()) result = ERROR_PATH_NOT_FOUND;
    else if (!buffer || load32(sizeIo) < bytes.size()) result = ERROR_INSUFFICIENT_BUFFER;
    else std::memcpy(ptr(buffer), bytes.data(), bytes.size());
    if (sizeIo) store32(sizeIo, uint32_t(bytes.size()));
    ctx.r3.u64 = completeOverlapped(ctx.r7.u32, result);
}
