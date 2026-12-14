// File system imports. Guest paths ("game:\...", "\Device\Cdrom0\...", "update:\...") map to
// host directories, matched case-insensitively like the console's file systems:
//   game files:   the title update's files first, then the base game's (both read-only)
//   update:       the title update's files
//   pdlcdata:     the title's own content data (music, ...): title update, then base game
//   anything else (cache:, saves, ...): the writable user directory
// Every path the game opens is logged once, as a record of what it reads.
#include "guest.h"
#include "objects.h"
#include <dirent.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
#include <algorithm>
#include <atomic>
#include <cstdlib>
#include <cstring>
#include <map>
#include <mutex>
#include <set>
#include <string>
#include <vector>

using namespace mcx;

namespace mcx { extern std::string g_gameDir, g_updateDir, g_userDir; }

namespace {

constexpr uint32_t STATUS_NO_SUCH_FILE = 0xC000000F, STATUS_END_OF_FILE = 0xC0000011,
                   STATUS_OBJECT_PATH_NOT_FOUND = 0xC000003A, STATUS_NO_MORE_FILES = 0x80000006,
                   STATUS_ACCESS_DENIED = 0xC0000022, STATUS_OBJECT_NAME_COLLISION = 0xC0000035,
                   STATUS_INVALID_PARAMETER = 0xC000000D;
constexpr uint32_t FILE_ATTRIBUTE_DIRECTORY = 0x10, FILE_ATTRIBUTE_NORMAL = 0x80, FILE_DIRECTORY_FILE = 1;

struct File : Object {
    int fd = -1;
    std::string path;
    bool dir = false;
    bool async = false;       // opened for overlapped I/O: reads and writes report STATUS_PENDING
    std::vector<std::string> listing;
    size_t next = 0;
    uint64_t pos = 0;
    std::mutex lock;
    ~File() override { if (fd >= 0) close(fd); }
    bool signalled(uint32_t) override { return true; }
};

std::mutex linkLock;
std::map<std::string, std::string> links;          // lowercase "name:" -> target path

std::string lower(std::string s) { std::transform(s.begin(), s.end(), s.begin(), ::tolower); return s; }

std::string ansiString(uint32_t s) {                // ANSI_STRING*
    if (!s) return {};
    return std::string(ptr<char>(load32(s + 4)), load16(s));
}

// OBJECT_ATTRIBUTES { u32 rootDirectory, ANSI_STRING* name, u32 attributes }
std::string objectName(uint32_t attributes) {
    std::string name = ansiString(load32(attributes + 4));
    uint32_t root = load32(attributes);
    if (root) if (auto dir = handleAs<File>(root)) return dir->path + "/" + name;   // already a host path
    return name;
}

// Case-insensitive lookup of a relative path under a host root; the last component may be
// missing (for creation) when allowMissingLast.
bool resolveUnder(const std::string& root, const std::vector<std::string>& parts, bool allowMissingLast, std::string& out) {
    std::string cur = root;
    for (size_t i = 0; i < parts.size(); i++) {
        std::string want = lower(parts[i]), found;
        if (DIR* d = opendir(cur.c_str())) {
            while (dirent* e = readdir(d)) if (lower(e->d_name) == want) { found = e->d_name; break; }
            closedir(d);
        }
        if (found.empty()) {
            if (allowMissingLast && i + 1 == parts.size()) found = parts[i];
            else return false;
        }
        cur += "/" + found;
    }
    out = cur;
    return true;
}

// Guest path -> host path. Paths that are already host paths (relative to a root handle) pass.
bool hostPath(std::string guest, bool forCreate, std::string& out) {
    for (int depth = 0; depth < 8; depth++) {
        // a host path (a mounted content package, or relative to a root directory handle)
        if (!guest.empty() && guest[0] == '/') {
            std::replace(guest.begin(), guest.end(), '\\', '/');
            out = guest;
            return true;
        }
        std::replace(guest.begin(), guest.end(), '/', '\\');
        if (guest.rfind("\\??\\", 0) == 0) guest = guest.substr(4);
        auto colon = guest.find(':');
        if (colon == std::string::npos) break;
        std::lock_guard g(linkLock);
        auto it = links.find(lower(guest.substr(0, colon + 1)));
        if (it == links.end()) break;
        guest = it->second + guest.substr(colon + 1);
    }
    std::string l = lower(guest), rest;
    std::vector<std::string> roots;
    auto starts = [&](const char* p) { if (l.rfind(p, 0) == 0) { rest = guest.substr(std::strlen(p)); return true; } return false; };
    if (starts("game:") || starts("d:") || starts("\\device\\cdrom0") || starts("\\device\\harddisk0\\partition1"))
        roots = {g_updateDir, g_gameDir};
    else if (starts("update:")) roots = {g_updateDir};
    // the title's own downloadable-content data (music, DLC images): shipped in the title update
    else if (starts("pdlcdata:")) roots = {g_updateDir, g_gameDir};
    else {
        auto colon = guest.find(':');
        std::string device = colon == std::string::npos ? "other" : lower(guest.substr(0, colon));
        device.erase(std::remove_if(device.begin(), device.end(), [](char c) { return !isalnum((unsigned char)c); }), device.end());
        rest = colon == std::string::npos ? guest : guest.substr(colon + 1);
        std::string dir = g_userDir + "/" + (device.empty() ? "root" : device);
        mkdir(dir.c_str(), 0755);
        roots = {dir};
    }
    std::vector<std::string> parts;
    for (size_t i = 0, j; i <= rest.size(); i = j + 1) {
        j = rest.find('\\', i); if (j == std::string::npos) j = rest.size();
        if (j > i) parts.push_back(rest.substr(i, j - i));
    }
    for (auto& r : roots) if (!r.empty() && resolveUnder(r, parts, false, out)) return true;
    for (auto& r : roots) if (!r.empty() && forCreate && resolveUnder(r, parts, true, out)) return true;
    return false;
}

// MCX_TRACE_FS=1: log every read, write, query and seek with its result.
bool traceFs() { static const bool on = getenv("MCX_TRACE_FS") != nullptr; return on; }

void logOpen(const std::string& guest, const std::string& host, bool ok) {
    static std::mutex m; static std::set<std::string> seen;
    std::lock_guard g(m);
    if (seen.insert(guest).second || traceFs()) log("open %s -> %s", guest.c_str(), ok ? host.c_str() : "(not found)");
}

uint64_t fileTime(const timespec& t) { return uint64_t(t.tv_sec) * 10000000ull + t.tv_nsec / 100 + 116444736000000000ull; }

// FILE_NETWORK_OPEN_INFORMATION
void writeNetworkOpenInfo(uint32_t info, const struct stat& st) {
    uint64_t t = fileTime(st.st_mtim);
    for (int i = 0; i < 4; i++) store64(info + i * 8, t);
    store64(info + 0x20, (uint64_t(st.st_size) + 4095) & ~4095ull);
    store64(info + 0x28, st.st_size);
    store32(info + 0x30, S_ISDIR(st.st_mode) ? FILE_ATTRIBUTE_DIRECTORY : FILE_ATTRIBUTE_NORMAL);
    store32(info + 0x34, 0);
}

void ioStatus(uint32_t iosb, uint32_t status, uint32_t information) {
    if (iosb) { store32(iosb, status); store32(iosb + 4, information); }
}

void signalEvent(uint32_t handle) {
    if (!handle) return;
    if (auto e = handleAs<Event>(handle)) modify([&] { e->state = true; });
}

// Opens a file or directory. disposition: 0 supersede, 1 open, 2 create, 3 open-if,
// 4 overwrite, 5 overwrite-if.
constexpr uint32_t STATUS_PENDING = 0x103, FILE_SYNCHRONOUS_IO_MASK = 0x30;

uint32_t openFile(uint32_t handlePtr, uint32_t attributes, uint32_t iosb, uint32_t disposition, uint32_t options) {
    std::string guest = objectName(attributes), host;
    bool create = disposition != 1 && disposition != 4;
    bool found = hostPath(guest, create, host);
    logOpen(guest, host, found);
    if (!found) { ioStatus(iosb, STATUS_OBJECT_PATH_NOT_FOUND, 0); return STATUS_OBJECT_PATH_NOT_FOUND; }
    struct stat st;
    bool exists = stat(host.c_str(), &st) == 0;
    if (!exists && !create) { ioStatus(iosb, STATUS_OBJECT_NAME_NOT_FOUND, 0); return STATUS_OBJECT_NAME_NOT_FOUND; }
    if (exists && disposition == 2) { ioStatus(iosb, STATUS_OBJECT_NAME_COLLISION, 0); return STATUS_OBJECT_NAME_COLLISION; }
    auto f = std::make_shared<File>();
    f->path = host;
    f->async = !(options & FILE_SYNCHRONOUS_IO_MASK);
    bool writableRoot = host.rfind(g_userDir, 0) == 0;
    if ((options & FILE_DIRECTORY_FILE) || (exists && S_ISDIR(st.st_mode))) {
        if (!exists && !(writableRoot && mkdir(host.c_str(), 0755) == 0)) { ioStatus(iosb, STATUS_ACCESS_DENIED, 0); return STATUS_ACCESS_DENIED; }
        f->dir = true;
    } else {
        int flags = writableRoot ? O_RDWR : O_RDONLY;
        if (writableRoot && create) flags |= O_CREAT;
        if (writableRoot && (disposition == 0 || disposition == 4 || disposition == 5)) flags |= O_TRUNC;
        f->fd = open(host.c_str(), flags, 0644);
        if (f->fd < 0) { ioStatus(iosb, STATUS_ACCESS_DENIED, 0); return STATUS_ACCESS_DENIED; }
    }
    store32(handlePtr, newHandle(f));
    ioStatus(iosb, STATUS_SUCCESS, exists ? 1 : 2);             // FILE_OPENED / FILE_CREATED
    return STATUS_SUCCESS;
}

uint32_t readAt(const std::shared_ptr<File>& f, uint32_t buffer, uint32_t length, uint32_t offsetPtr, uint32_t iosb) {
    std::lock_guard g(f->lock);
    uint64_t off = f->pos;
    if (offsetPtr) { uint64_t o = load64(offsetPtr); if (o != 0xFFFFFFFFFFFFFFFEull) off = o; }
    ssize_t n = pread(f->fd, ptr(buffer), length, off);
    if (traceFs()) log("read %s @%llu len %u -> %zd", f->path.c_str(), (unsigned long long)off, length, n);
    if (n <= 0 && length) { ioStatus(iosb, STATUS_END_OF_FILE, 0); return STATUS_END_OF_FILE; }
    f->pos = off + n;
    ioStatus(iosb, STATUS_SUCCESS, uint32_t(n));
    return STATUS_SUCCESS;
}

} // namespace

namespace mcx {
// Guest path ("game:\res\...png") -> host path of an existing file, for runtime code that reads
// game files itself (e.g. the graphics layer's image loading).
bool resolveGamePath(const std::string& guest, std::string& host) { return hostPath(guest, false, host); }
void mountPath(const std::string& name, const std::string& hostDir) {
    std::lock_guard g(linkLock);
    if (hostDir.empty()) links.erase(lower(name + ":")); else links[lower(name + ":")] = hostDir;
}
}

// NtCreateFile(handle*, access, objectAttributes, ioStatus*, allocationSize*, fileAttributes,
//              shareAccess, disposition, options (on the stack))
MCX_IMPORT(NtCreateFile) {
    uint32_t options = load32(ctx.r1.u32 + 0x54);
    ctx.r3.u64 = openFile(ctx.r3.u32, ctx.r5.u32, ctx.r6.u32, ctx.r10.u32, options);
}
// NtOpenFile(handle*, access, objectAttributes, ioStatus*, shareAccess, options)
MCX_IMPORT(NtOpenFile) { ctx.r3.u64 = openFile(ctx.r3.u32, ctx.r5.u32, ctx.r6.u32, 1, ctx.r8.u32); }

// NtQueryFullAttributesFile(objectAttributes, FILE_NETWORK_OPEN_INFORMATION*)
MCX_IMPORT(NtQueryFullAttributesFile) {
    std::string guest = objectName(ctx.r3.u32), host;
    struct stat st;
    bool ok = hostPath(guest, false, host) && stat(host.c_str(), &st) == 0;
    logOpen(guest, host, ok);
    if (ok) writeNetworkOpenInfo(ctx.r4.u32, st);
    ctx.r3.u64 = ok ? STATUS_SUCCESS : STATUS_OBJECT_NAME_NOT_FOUND;
}

// NtReadFile(handle, event, apcRoutine, apcContext, ioStatus*, buffer, length, byteOffset*)
MCX_IMPORT(NtReadFile) {
    if (ctx.r5.u32) { static std::atomic<int> n; if (n++ < 3) log("NtReadFile with an APC routine (0x%08X): APCs are not delivered", ctx.r5.u32); }
    auto f = handleAs<File>(ctx.r3.u32);
    if (!f || f->fd < 0) { ctx.r3.u64 = STATUS_INVALID_HANDLE; return; }
    uint32_t event = ctx.r4.u32;
    uint32_t status = readAt(f, ctx.r8.u32, ctx.r9.u32, ctx.r10.u32, ctx.r7.u32);
    signalEvent(event);
    // an overlapped read is reported as pending even though the data is already in place and the
    // status block is complete: callers (the storage system) treat it as asynchronous
    ctx.r3.u64 = f->async && status == STATUS_SUCCESS ? STATUS_PENDING : status;
}

// NtReadFileScatter(handle, event, apcRoutine, apcContext, ioStatus*, segments*, length, byteOffset*)
// segments: one guest page address per 4 KB of the read
MCX_IMPORT(NtReadFileScatter) {
    auto f = handleAs<File>(ctx.r3.u32);
    if (!f || f->fd < 0) { ctx.r3.u64 = STATUS_INVALID_HANDLE; return; }
    uint32_t event = ctx.r4.u32, iosb = ctx.r7.u32, segments = ctx.r8.u32, length = ctx.r9.u32, offsetPtr = ctx.r10.u32;
    uint64_t off; { std::lock_guard g(f->lock); off = f->pos; }
    if (offsetPtr) { uint64_t o = load64(offsetPtr); if (o != 0xFFFFFFFFFFFFFFFEull) off = o; }
    uint32_t done = 0;
    for (uint32_t i = 0; done < length; i++) {
        uint32_t chunk = std::min<uint32_t>(0x1000, length - done);
        ssize_t n = pread(f->fd, ptr(load32(segments + i * 8)), chunk, off + done);
        if (n <= 0) break;
        done += uint32_t(n);
        if (uint32_t(n) < chunk) break;
    }
    { std::lock_guard g(f->lock); f->pos = off + done; }
    uint32_t status = done || !length ? STATUS_SUCCESS : STATUS_END_OF_FILE;
    ioStatus(iosb, status, done);
    signalEvent(event);
    ctx.r3.u64 = status;
}

// NtWriteFile(handle, event, apcRoutine, apcContext, ioStatus*, buffer, length, byteOffset*)
MCX_IMPORT(NtWriteFile) {
    auto f = handleAs<File>(ctx.r3.u32);
    if (!f || f->fd < 0) { ctx.r3.u64 = STATUS_INVALID_HANDLE; return; }
    uint32_t event = ctx.r4.u32, iosb = ctx.r7.u32, buffer = ctx.r8.u32, length = ctx.r9.u32, offsetPtr = ctx.r10.u32;
    std::lock_guard g(f->lock);
    uint64_t off = f->pos;
    if (offsetPtr) { uint64_t o = load64(offsetPtr); if (o != 0xFFFFFFFFFFFFFFFEull) off = o; }
    ssize_t n = pwrite(f->fd, ptr(buffer), length, off);
    uint32_t status = n < 0 ? STATUS_ACCESS_DENIED : STATUS_SUCCESS;
    if (n > 0) f->pos = off + n;
    ioStatus(iosb, status, n > 0 ? uint32_t(n) : 0);
    signalEvent(event);
    ctx.r3.u64 = f->async && status == STATUS_SUCCESS ? STATUS_PENDING : status;
}

MCX_IMPORT(NtFlushBuffersFile) { ioStatus(ctx.r4.u32, STATUS_SUCCESS, 0); ctx.r3.u64 = STATUS_SUCCESS; }

// NtQueryInformationFile(handle, ioStatus*, info*, length, class)
MCX_IMPORT(NtQueryInformationFile) {
    auto f = handleAs<File>(ctx.r3.u32);
    uint32_t iosb = ctx.r4.u32, info = ctx.r5.u32, cls = ctx.r7.u32;
    struct stat st;
    if (!f || stat(f->path.c_str(), &st) != 0) { ctx.r3.u64 = STATUS_INVALID_HANDLE; return; }
    uint32_t size = 0;
    if (traceFs()) log("query info %s class %u", f->path.c_str(), cls);
    switch (cls) {
    case 5:  // FileStandardInformation
        store64(info, (uint64_t(st.st_size) + 4095) & ~4095ull); store64(info + 8, st.st_size);
        store32(info + 0x10, 1); store8(info + 0x14, 0); store8(info + 0x15, f->dir); size = 0x18; break;
    case 14: { std::lock_guard g(f->lock); store64(info, f->pos); size = 8; break; }   // FilePositionInformation
    case 34: writeNetworkOpenInfo(info, st); size = 0x38; break;                       // FileNetworkOpenInformation
    default:
        log("NtQueryInformationFile: class %u not implemented", cls);
        ctx.r3.u64 = STATUS_INVALID_PARAMETER; return;
    }
    ioStatus(iosb, STATUS_SUCCESS, size);
    ctx.r3.u64 = STATUS_SUCCESS;
}

// NtSetInformationFile(handle, ioStatus*, info*, length, class)
MCX_IMPORT(NtSetInformationFile) {
    auto f = handleAs<File>(ctx.r3.u32);
    uint32_t iosb = ctx.r4.u32, info = ctx.r5.u32, cls = ctx.r7.u32;
    if (!f) { ctx.r3.u64 = STATUS_INVALID_HANDLE; return; }
    uint32_t status = STATUS_SUCCESS;
    if (traceFs()) log("set info %s class %u value %llu", f->path.c_str(), cls, (unsigned long long)load64(info));
    switch (cls) {
    case 14: { std::lock_guard g(f->lock); f->pos = load64(info); break; }             // position
    case 20: if (f->fd < 0 || ftruncate(f->fd, off_t(load64(info))) != 0) status = STATUS_ACCESS_DENIED; break;  // end of file
    case 13: if (load8(info) && f->path.rfind(g_userDir, 0) == 0) { if (f->dir) rmdir(f->path.c_str()); else unlink(f->path.c_str()); } break;  // disposition
    case 19: break;                      // allocation size: host files grow on write
    default: log("NtSetInformationFile: class %u not implemented", cls); status = STATUS_INVALID_PARAMETER;
    }
    ioStatus(iosb, status, 0);
    ctx.r3.u64 = status;
}

// NtQueryVolumeInformationFile(handle, ioStatus*, info*, length, class)
MCX_IMPORT(NtQueryVolumeInformationFile) {
    uint32_t iosb = ctx.r4.u32, info = ctx.r5.u32, cls = ctx.r7.u32;
    if (cls == 3) {                     // FileFsSizeInformation: report 4 GB, half free
        store64(info, 0x100000); store64(info + 8, 0x80000); store32(info + 0x10, 1); store32(info + 0x14, 4096);
        ioStatus(iosb, STATUS_SUCCESS, 0x18); ctx.r3.u64 = STATUS_SUCCESS; return;
    }
    if (cls == 5) {                     // FileFsAttributeInformation
        store32(info, 0); store32(info + 4, 255); store32(info + 8, 4); std::memcpy(ptr(info + 12), "FATX", 4);
        ioStatus(iosb, STATUS_SUCCESS, 16); ctx.r3.u64 = STATUS_SUCCESS; return;
    }
    log("NtQueryVolumeInformationFile: class %u not implemented", cls);
    ctx.r3.u64 = STATUS_INVALID_PARAMETER;
}

// NtQueryDirectoryFile(handle, event, apcRoutine, apcContext, ioStatus*, info*, length,
//                      fileName* (pattern), restartScan (on the stack)); one entry per call
MCX_IMPORT(NtQueryDirectoryFile) {
    auto f = handleAs<File>(ctx.r3.u32);
    uint32_t iosb = ctx.r7.u32, info = ctx.r8.u32, length = ctx.r9.u32;
    std::string pattern = lower(ansiString(ctx.r10.u32));
    bool restart = load32(ctx.r1.u32 + 0x54) & 0xFF;
    if (!f || !f->dir) { ctx.r3.u64 = STATUS_INVALID_HANDLE; return; }
    std::lock_guard g(f->lock);
    if (restart || f->listing.empty()) {
        f->listing.clear(); f->next = 0;
        if (DIR* d = opendir(f->path.c_str())) {
            while (dirent* e = readdir(d)) {
                std::string n = e->d_name;
                if (n == "." || n == "..") continue;
                std::string ln = lower(n);
                bool match = pattern.empty() || pattern == "*" || pattern == "*.*" || ln == pattern ||
                    (pattern[0] == '*' && ln.size() >= pattern.size() - 1 && ln.compare(ln.size() - (pattern.size() - 1), std::string::npos, pattern, 1) == 0);
                if (match) f->listing.push_back(n);
            }
            closedir(d);
        }
        if (f->listing.empty()) { ioStatus(iosb, STATUS_NO_SUCH_FILE, 0); ctx.r3.u64 = STATUS_NO_SUCH_FILE; return; }
    }
    if (f->next >= f->listing.size()) { ioStatus(iosb, STATUS_NO_MORE_FILES, 0); ctx.r3.u64 = STATUS_NO_MORE_FILES; return; }
    const std::string& name = f->listing[f->next];
    if (0x40 + name.size() > length) { ctx.r3.u64 = 0x80000005; return; }              // buffer overflow
    f->next++;
    struct stat st{};
    stat((f->path + "/" + name).c_str(), &st);
    std::memset(ptr(info), 0, 0x40);
    uint64_t t = fileTime(st.st_mtim);
    for (int i = 0; i < 4; i++) store64(info + 8 + i * 8, t);
    store64(info + 0x28, st.st_size); store64(info + 0x30, (uint64_t(st.st_size) + 4095) & ~4095ull);
    store32(info + 0x38, S_ISDIR(st.st_mode) ? FILE_ATTRIBUTE_DIRECTORY : FILE_ATTRIBUTE_NORMAL);
    store32(info + 0x3C, uint32_t(name.size()));
    std::memcpy(ptr(info + 0x40), name.data(), name.size());
    ioStatus(iosb, STATUS_SUCCESS, uint32_t(0x40 + name.size()));
    ctx.r3.u64 = STATUS_SUCCESS;
}

// ObCreateSymbolicLink(name*, target*) (ANSI_STRING*): e.g. "\??\cache:" -> "\Device\..."
MCX_IMPORT(ObCreateSymbolicLink) {
    std::string name = lower(ansiString(ctx.r3.u32)), target = ansiString(ctx.r4.u32);
    if (name.rfind("\\??\\", 0) == 0) name = name.substr(4);
    log("symbolic link %s -> %s", name.c_str(), target.c_str());
    std::lock_guard g(linkLock);
    links[name] = target;
    ctx.r3.u64 = STATUS_SUCCESS;
}
MCX_IMPORT(ObDeleteSymbolicLink) {
    std::string name = lower(ansiString(ctx.r3.u32));
    if (name.rfind("\\??\\", 0) == 0) name = name.substr(4);
    std::lock_guard g(linkLock);
    links.erase(name);
    ctx.r3.u64 = STATUS_SUCCESS;
}
