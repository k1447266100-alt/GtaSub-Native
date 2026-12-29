// GtaSub-Native Linux port: small Win32 compatibility + PengVIn mod host bridge.
// Built as part of the PengVIn mod (libgtasub.so); not a general Windows emulator.
#pragma once

#include <pthread.h>
#include <signal.h>
#include <time.h>
#include <unistd.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/types.h>
#include <sys/uio.h>
#include <wchar.h>
#include <vector>
#include <utility>
#include <string>
#include <map>
#include <fstream>
#include <algorithm>
#include <sstream>

typedef int errno_t;

#include "pengvin_mod.hpp"

typedef int32_t LONG;
typedef int64_t LONG64;
typedef int64_t LONGLONG;
typedef uint32_t DWORD;
typedef uint32_t UINT;
typedef uint32_t UINT32;
typedef uint64_t ULONGLONG;
typedef uint64_t DWORD64;
typedef int BOOL;
typedef void* HANDLE;
typedef void* HMODULE;
typedef void* LPVOID;
typedef const void* LPCVOID;
typedef float FLOAT;
typedef uint64_t QWORD;

typedef union { int64_t QuadPart; uint64_t u; } LARGE_INTEGER;

#define MAX_PATH 1024
#define TRUE 1
#define FALSE 0
#define INVALID_HANDLE_VALUE ((HANDLE)(intptr_t)-1)
#define INVALID_FILE_ATTRIBUTES ((DWORD)-1)
#define FILE_ATTRIBUTE_DIRECTORY 0x10
#define PAGE_NOACCESS 0x01
#define PAGE_READWRITE 0x04
#define PAGE_GUARD 0x100
#define PAGE_EXECUTE_READWRITE 0x40
#define MEM_COMMIT 0x1000
#define MEM_RESERVE 0x2000
#define MOVEFILE_REPLACE_EXISTING 0x1
#define MOVEFILE_WRITE_THROUGH 0x8
#define EXCEPTION_EXECUTE_HANDLER 1
#define TH32CS_SNAPPROCESS 0x2
#define WINAPI
#define APIENTRY
#define __cdecl
#define __stdcall
#define GTASUB_WIN64_CALL __attribute__((ms_abi))

typedef struct CRITICAL_SECTION { pthread_mutex_t m; } CRITICAL_SECTION;
typedef struct SYSTEMTIME {
    uint16_t wYear, wMonth, wDayOfWeek, wDay, wHour, wMinute, wSecond, wMilliseconds;
} SYSTEMTIME;
typedef struct MEMORY_BASIC_INFORMATION {
    void* BaseAddress; void* AllocationBase; DWORD AllocationProtect;
    size_t RegionSize; DWORD State; DWORD Protect; DWORD Type;
} MEMORY_BASIC_INFORMATION;

// Linux mod dir as wide string with backslash separators (the probe code uses L'\\').
static wchar_t g_linuxModDirW[MAX_PATH]{};
static wchar_t g_linuxModulePathW[MAX_PATH]{};
static char g_linuxModDirUtf8[4096]{};
static const pengvin_host_api_t* g_pvHost = nullptr;
static bool g_layoutMode = false;
static int g_pvPendWheel = 0, g_pvPendDx = 0, g_pvPendDy = 0;
static std::string g_layoutMouseWritten;
static uintptr_t g_linuxNativeArgs[32]{};
static int g_linuxNativeArgc = 0;
static uint64_t g_linuxNativeHash = 0;
static uint64_t g_linuxNativeRet[16]{};

static void linuxUtf8ToWide(const char* in, wchar_t* out, size_t cap) {
    size_t n = 0;
    if (!in || !cap) return;
    for (const unsigned char* p = (const unsigned char*)in; *p && n + 1 < cap;) {
        uint32_t cp;
        if (*p < 0x80) cp = *p++;
        else if ((*p & 0xE0) == 0xC0 && p[1]) { cp = ((*p & 0x1F) << 6) | (p[1] & 0x3F); p += 2; }
        else if ((*p & 0xF0) == 0xE0 && p[1] && p[2]) {
            cp = ((*p & 0x0F) << 12) | ((p[1] & 0x3F) << 6) | (p[2] & 0x3F); p += 3;
        } else if ((*p & 0xF8) == 0xF0 && p[1] && p[2] && p[3]) {
            cp = ((*p & 0x07) << 18) | ((p[1] & 0x3F) << 12) | ((p[2] & 0x3F) << 6) | (p[3] & 0x3F); p += 4;
        } else { cp = '?'; ++p; }
        out[n++] = (wchar_t)(cp == '\\' ? '/' : cp);
    }
    out[n] = 0;
}

static void linuxSetModDir(const char* dirUtf8) {
    if (!dirUtf8) return;
    strncpy(g_linuxModDirUtf8, dirUtf8, sizeof(g_linuxModDirUtf8) - 1);
    linuxUtf8ToWide(dirUtf8, g_linuxModDirW, MAX_PATH);
    // GetModuleFileNameW only needs a slash right before the filename.
    wchar_t tmp[MAX_PATH]{};
    wcsncpy(tmp, g_linuxModDirW, MAX_PATH - 1);
    wcscat(tmp, L"\\libgtasub.so");
    for (wchar_t* q = tmp; *q; ++q) if (*q == L'/') *q = L'\\';
    wcsncpy(g_linuxModulePathW, tmp, MAX_PATH - 1);
}

static void linuxWidePathToUtf8(const wchar_t* w, char* out, size_t cap) {
    size_t n = 0;
    if (!w || !cap) return;
    for (; *w && n + 4 < cap; ++w) {
        uint32_t cp = (uint32_t)*w;
        if (cp == '\\') cp = '/';
        if (cp < 0x80) out[n++] = (char)cp;
        else if (cp < 0x800) { out[n++] = (char)(0xC0 | (cp >> 6)); out[n++] = (char)(0x80 | (cp & 0x3F)); }
        else if (cp < 0x10000) {
            out[n++] = (char)(0xE0 | (cp >> 12)); out[n++] = (char)(0x80 | ((cp >> 6) & 0x3F));
            out[n++] = (char)(0x80 | (cp & 0x3F));
        } else {
            out[n++] = (char)(0xF0 | (cp >> 18)); out[n++] = (char)(0x80 | ((cp >> 12) & 0x3F));
            out[n++] = (char)(0x80 | ((cp >> 6) & 0x3F)); out[n++] = (char)(0x80 | (cp & 0x3F));
        }
    }
    out[n] = 0;
}

static DWORD GetModuleFileNameW(HMODULE, wchar_t* buf, DWORD cap) {
    if (!buf || !cap) return 0;
    size_t len = wcslen(g_linuxModulePathW);
    if (len >= cap) len = cap - 1;
    wmemcpy(buf, g_linuxModulePathW, len);
    buf[len] = 0;
    return (DWORD)len;
}
static DWORD GetModuleFileNameA(HMODULE, char* buf, DWORD cap) {
    if (!buf || !cap) return 0;
    char tmp[MAX_PATH * 4]{};
    linuxWidePathToUtf8(g_linuxModulePathW, tmp, sizeof tmp);
    size_t len = strlen(tmp);
    if (len >= cap) len = cap - 1;
    memcpy(buf, tmp, len);
    buf[len] = 0;
    return (DWORD)len;
}
static HMODULE GetModuleHandleW(const wchar_t*) { return nullptr; }
static void* GetProcAddress(HMODULE, const char*) { return nullptr; }
static DWORD GetLastError() { return errno; }
static void SetLastError(DWORD e) { errno = (int)e; }
static HANDLE GetCurrentProcess() { return (HANDLE)(intptr_t)getpid(); }
static void FlushInstructionCache(HANDLE, const void*, size_t) { __builtin___clear_cache((char*)0, (char*)0); }
static void DisableThreadLibraryCalls(HMODULE) {}
static LONG CoInitializeEx(void*, DWORD) { return 0; }

static void InitializeCriticalSection(CRITICAL_SECTION* cs) {
    pthread_mutexattr_t a;
    pthread_mutexattr_init(&a);
    pthread_mutexattr_settype(&a, PTHREAD_MUTEX_RECURSIVE);
    pthread_mutex_init(&cs->m, &a);
    pthread_mutexattr_destroy(&a);
}
static void DeleteCriticalSection(CRITICAL_SECTION* cs) { pthread_mutex_destroy(&cs->m); }
static void EnterCriticalSection(CRITICAL_SECTION* cs) { pthread_mutex_lock(&cs->m); }
static void LeaveCriticalSection(CRITICAL_SECTION* cs) { pthread_mutex_unlock(&cs->m); }

static LONG InterlockedIncrement(volatile LONG* p) { return __atomic_add_fetch(p, 1, __ATOMIC_SEQ_CST); }
static LONG InterlockedExchange(volatile LONG* p, LONG v) { return __atomic_exchange_n(p, v, __ATOMIC_SEQ_CST); }
static LONG InterlockedCompareExchange(volatile LONG* p, LONG v, LONG c) {
    __atomic_compare_exchange_n(p, &c, v, false, __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST);
    return c;
}
static LONG64 InterlockedExchange64(volatile LONG64* p, LONG64 v) { return __atomic_exchange_n(p, v, __ATOMIC_SEQ_CST); }
static LONG64 InterlockedCompareExchange64(volatile LONG64* p, LONG64 v, LONG64 c) {
    __atomic_compare_exchange_n(p, &c, v, false, __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST);
    return c;
}

static ULONGLONG GetTickCount64() {
    struct timespec ts{};
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (ULONGLONG)ts.tv_sec * 1000ULL + (ULONGLONG)(ts.tv_nsec / 1000000ULL);
}
static DWORD GetTickCount() { return (DWORD)GetTickCount64(); }
static BOOL QueryPerformanceFrequency(LARGE_INTEGER* f) { if (f) f->QuadPart = 1000000000LL; return TRUE; }
static BOOL QueryPerformanceCounter(LARGE_INTEGER* c) {
    struct timespec ts{};
    clock_gettime(CLOCK_MONOTONIC, &ts);
    if (c) c->QuadPart = (int64_t)ts.tv_sec * 1000000000LL + ts.tv_nsec;
    return TRUE;
}
static void Sleep(DWORD ms) { struct timespec ts{ (time_t)(ms / 1000), (long)((ms % 1000) * 1000000L) }; nanosleep(&ts, nullptr); }

static void GetLocalTime(SYSTEMTIME* st) {
    struct timespec ts{}; struct tm tmv{};
    clock_gettime(CLOCK_REALTIME, &ts);
    localtime_r(&ts.tv_sec, &tmv);
    st->wYear = (uint16_t)(tmv.tm_year + 1900); st->wMonth = (uint16_t)(tmv.tm_mon + 1);
    st->wDayOfWeek = (uint16_t)tmv.tm_wday; st->wDay = (uint16_t)tmv.tm_mday;
    st->wHour = (uint16_t)tmv.tm_hour; st->wMinute = (uint16_t)tmv.tm_min;
    st->wSecond = (uint16_t)tmv.tm_sec; st->wMilliseconds = (uint16_t)(ts.tv_nsec / 1000000);
}

static errno_t _wfopen_s(FILE** fp, const wchar_t* path, const wchar_t* mode) {
    if (!fp) return EINVAL;
    *fp = nullptr;
    char p8[8192]{}, m8[32]{};
    linuxWidePathToUtf8(path, p8, sizeof p8);
    linuxWidePathToUtf8(mode, m8, sizeof m8);
    *fp = fopen(p8, m8);
    return *fp ? 0 : errno;
}
static size_t wcscpy_s(wchar_t* dst, size_t cap, const wchar_t* src) {
    if (!dst || !cap) return 0;
    if (!src) { dst[0] = 0; return 0; }
    size_t n = 0;
    while (src[n] && n + 1 < cap) { dst[n] = src[n]; ++n; }
    dst[n] = 0;
    return n;
}
static size_t wcscat_s(wchar_t* dst, size_t cap, const wchar_t* src) {
    if (!dst || !cap) return 0;
    size_t n = wcslen(dst);
    size_t i = 0;
    while (src[i] && n + 1 < cap) dst[n++] = src[i++];
    dst[n] = 0;
    return n;
}
template <size_t N> static size_t wcscpy_s(wchar_t (&dst)[N], const wchar_t* src) {
    return wcscpy_s(dst, N, src);
}
template <size_t N> static size_t wcscat_s(wchar_t (&dst)[N], const wchar_t* src) {
    return wcscat_s(dst, N, src);
}
static int swprintf_s(wchar_t* dst, size_t cap, const wchar_t* fmt, ...) {
    va_list ap; va_start(ap, fmt);
    int n = vswprintf(dst, cap, fmt, ap);
    va_end(ap);
    return n;
}
static int _wcsicmp(const wchar_t* a, const wchar_t* b) { return ::wcscasecmp(a, b); }

static BOOL MoveFileExW(const wchar_t* from, const wchar_t* to, DWORD) {
    char a[8192]{}, b[8192]{};
    linuxWidePathToUtf8(from, a, sizeof a);
    linuxWidePathToUtf8(to, b, sizeof b);
    return rename(a, b) == 0;
}
static BOOL DeleteFileW(const wchar_t* path) {
    char p[8192]{}; linuxWidePathToUtf8(path, p, sizeof p);
    return unlink(p) == 0;
}
static DWORD GetFileAttributesW(const wchar_t* path) {
    char p[8192]{}; linuxWidePathToUtf8(path, p, sizeof p);
    struct stat st{};
    if (stat(p, &st) != 0) return INVALID_FILE_ATTRIBUTES;
    DWORD a = 0;
    if (S_ISDIR(st.st_mode)) a |= FILE_ATTRIBUTE_DIRECTORY;
    return a ? a : 0x80;
}
static DWORD GetEnvironmentVariableW(const wchar_t* name, wchar_t* out, DWORD cap) {
    char n8[256]{}, v8[4096]{};
    linuxWidePathToUtf8(name, n8, sizeof n8);
    const char* v = getenv(n8);
    if (!v) return 0;
    strncpy(v8, v, sizeof(v8) - 1);
    wchar_t tmp[4096]{};
    linuxUtf8ToWide(v8, tmp, 4096);
    size_t len = wcslen(tmp);
    if (out && cap) wcscpy_s(out, cap, tmp);
    return (DWORD)len;
}

struct LinuxMapCache { uintptr_t lo, hi; int readable; };
static __thread LinuxMapCache g_linuxMapCache{0, 0, 0};
static volatile int g_linuxPvrUnavailable = 0;

static bool linuxCheckReadable(uintptr_t addr, size_t len) {
    if (!addr || !len) return false;
    uintptr_t end = addr + len;
    if (end < addr) return false;
    LinuxMapCache& c = g_linuxMapCache;
    if (c.lo && addr >= c.lo && end <= c.hi && c.readable == 1) return true;
    FILE* f = fopen("/proc/self/maps", "r");
    if (!f) return false;
    char line[1024];
    bool ok = false;
    while (fgets(line, sizeof line, f)) {
        unsigned long long lo = 0, hi = 0;
        char perms[8]{};
        if (sscanf(line, "%llx-%llx %7s", &lo, &hi, perms) != 3) continue;
        if (addr >= (uintptr_t)lo && addr < (uintptr_t)hi) {
            bool r = perms[0] == 'r';
            c.lo = (uintptr_t)lo; c.hi = (uintptr_t)hi; c.readable = r ? 1 : -1;
            ok = r && end <= (uintptr_t)hi;
            break;
        }
    }
    fclose(f);
    return ok;
}

static BOOL ReadProcessMemory(HANDLE, const void* src, void* dst, size_t len, size_t* readOut) {
    if (readOut) *readOut = 0;
    if (!src || !dst) return FALSE;
    if (!__atomic_load_n(&g_linuxPvrUnavailable, __ATOMIC_RELAXED)) {
        struct iovec local{ dst, len };
        struct iovec remote{ const_cast<void*>(src), len };
        ssize_t n = process_vm_readv(getpid(), &local, 1, &remote, 1, 0);
        if (n == (ssize_t)len) {
            if (readOut) *readOut = len;
            return TRUE;
        }
        if (n >= 0) return FALSE;
        if (errno == ENOSYS || errno == EPERM) {
            __atomic_store_n(&g_linuxPvrUnavailable, 1, __ATOMIC_RELAXED);
        } else {
            return FALSE;
        }
    }
    if (!linuxCheckReadable((uintptr_t)src, len)) return FALSE;
    memcpy(dst, src, len);
    if (readOut) *readOut = len;
    return TRUE;
}

static BOOL VirtualQuery(const void* addr, MEMORY_BASIC_INFORMATION* mbi, size_t len) {
    if (!mbi || len < sizeof(*mbi)) return FALSE;
    FILE* f = fopen("/proc/self/maps", "r");
    if (!f) return FALSE;
    uintptr_t target = (uintptr_t)addr;
    char line[1024];
    BOOL ok = FALSE;
    while (fgets(line, sizeof line, f)) {
        unsigned long long lo = 0, hi = 0;
        char perms[8]{};
        if (sscanf(line, "%llx-%llx %7s", &lo, &hi, perms) != 3) continue;
        if (target >= lo && target < hi) {
            memset(mbi, 0, sizeof(*mbi));
            mbi->BaseAddress = (void*)(uintptr_t)lo;
            mbi->RegionSize = (size_t)(hi - lo);
            mbi->State = MEM_COMMIT;
            mbi->Protect = (perms[0] == 'r') ? (perms[1] == 'w' ? PAGE_READWRITE : 0x02) : 0x01;
            ok = TRUE;
            break;
        }
    }
    fclose(f);
    return ok;
}

static LPVOID VirtualAlloc(LPVOID, size_t size, DWORD, DWORD) {
    void* p = mmap(nullptr, size ? size : 4096, PROT_READ | PROT_WRITE | PROT_EXEC,
                   MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    return p == MAP_FAILED ? nullptr : p;
}
static BOOL VirtualProtect(LPVOID addr, size_t size, DWORD, DWORD* old) {
    if (old) *old = PAGE_EXECUTE_READWRITE;
    uintptr_t page = (uintptr_t)addr & ~(uintptr_t)4095;
    size_t rounded = ((uintptr_t)size + 4095) & ~(size_t)4095;
    return mprotect((void*)page, rounded, PROT_READ | PROT_WRITE | PROT_EXEC) == 0;
}

// Cross-thread + runtime detour install through PengVIn's hook API.
static BOOL installPengVInDetour(uintptr_t target, const uint8_t* expected, size_t expectedLen,
                                 void* detour, void** original, const char* name) {
    if (!g_pvHost || !g_pvHost->hooks.install_detour) return FALSE;
    uintptr_t tramp = 0;
    bool ok = g_pvHost->hooks.install_detour(g_pvHost->hooks.ctx, target, expected, expectedLen,
                                             (uintptr_t)detour, &tramp);
    if (ok && tramp) {
        *original = (void*)tramp;
        return TRUE;
    }
    return FALSE;
}

// Native call bridge: every native call comes from the script fiber.
static void linuxNativeInit(uint64_t hash) { g_linuxNativeHash = hash; g_linuxNativeArgc = 0; }
static void linuxNativePush64(uint64_t arg) {
    if (g_linuxNativeArgc < 32) g_linuxNativeArgs[g_linuxNativeArgc++] = arg;
}
static uint64_t* linuxNativeCall() {
    if (!g_pvHost || !g_pvHost->natives.invoke) return nullptr;
    memset(g_linuxNativeRet, 0, sizeof g_linuxNativeRet);
    bool ok = g_pvHost->natives.invoke(g_linuxNativeHash, g_linuxNativeArgs,
                                       (size_t)g_linuxNativeArgc, g_linuxNativeRet, 4);
    return ok ? g_linuxNativeRet : nullptr;
}
static BOOL linuxNativeExists(uint64_t hash) {
    return (g_pvHost && g_pvHost->natives.exists && g_pvHost->natives.exists(hash)) ? TRUE : FALSE;
}

// ---- Linux overlay bridge: Python sidecar renders layers to PNG, this watches state.txt ----
struct LinuxOverlayLayer {
    char name[32];
    char file[256];
    uint64_t key;
    float x, y, w, h;      // 3840x2160 base coordinates
    std::vector<uint8_t> bytes;
};
static pthread_mutex_t g_linuxOverlayLock = PTHREAD_MUTEX_INITIALIZER;
static std::vector<LinuxOverlayLayer> g_linuxOverlayLayers;
static uint64_t g_linuxOverlayRev = 0;
static volatile int g_linuxOverlayRun = 0;
static int g_linuxPid = -1;

static bool linuxReadFileBytes(const char* path, std::vector<uint8_t>& out) {
    FILE* f = fopen(path, "rb");
    if (!f) return false;
    fseek(f, 0, SEEK_END);
    long n = ftell(f);
    fseek(f, 0, SEEK_SET);
    if (n <= 0 || n > 32 * 1024 * 1024) { fclose(f); return false; }
    out.resize((size_t)n);
    size_t got = fread(out.data(), 1, (size_t)n, f);
    fclose(f);
    out.resize(got);
    return got > 0;
}

static void* linuxOverlayWatcher(void*) {
    char statePath[8192]{};
    snprintf(statePath, sizeof statePath, "%s/overlay/state.txt", g_linuxModDirUtf8);
    time_t lastSec = 0;
    long lastNsec = -1;
    long lastSize = -1;
    while (g_linuxOverlayRun) {
        struct stat st{};
        if (stat(statePath, &st) == 0 &&
            (st.st_mtim.tv_sec != lastSec || st.st_mtim.tv_nsec != lastNsec || st.st_size != lastSize)) {
            lastSec = st.st_mtim.tv_sec; lastNsec = st.st_mtim.tv_nsec; lastSize = st.st_size;
            FILE* f = fopen(statePath, "rb");
            if (f) {
                std::vector<LinuxOverlayLayer> next;
                char line[1024];
                while (fgets(line, sizeof line, f)) {
                    unsigned long long rev = 0, key = 0;
                    char name[32]{}, file[256]{};
                    float x = 0, y = 0, w = 0, h = 0;
                    if (sscanf(line, "rev %llu", &rev) == 1) { g_linuxOverlayRev = rev; continue; }
                    if (sscanf(line, "%31s %llu %f %f %f %f %255s", name, &key, &x, &y, &w, &h, file) == 7) {
                        LinuxOverlayLayer L{};
                        strncpy(L.name, name, sizeof(L.name) - 1);
                        strncpy(L.file, file, sizeof(L.file) - 1);
                        L.key = key; L.x = x; L.y = y; L.w = w; L.h = h;
                        char png[8192]{};
                        snprintf(png, sizeof png, "%s/overlay/%s", g_linuxModDirUtf8, file);
                        if (linuxReadFileBytes(png, L.bytes)) next.push_back(std::move(L));
                    }
                }
                fclose(f);
                pthread_mutex_lock(&g_linuxOverlayLock);
                g_linuxOverlayLayers.swap(next);
                pthread_mutex_unlock(&g_linuxOverlayLock);
            }
        }
        usleep(40000);
    }
    return nullptr;
}

struct LinuxLoadedLayer { uint64_t key = 0; bool loaded = false; uint32_t w = 0, h = 0; };
static LinuxLoadedLayer g_linuxLoaded[16];

static void linuxOverlayDraw(uintptr_t, const pengvin_overlay_t* surface) {
    if (!surface || !g_linuxOverlayRun) return;
    uint64_t revNow = 0;
    pthread_mutex_lock(&g_linuxOverlayLock);
    revNow = g_linuxOverlayRev;
    pthread_mutex_unlock(&g_linuxOverlayLock);
    if (!revNow) {
        for (auto& s : g_linuxLoaded) {
            if (s.loaded) { surface->image_release_memory(surface->ctx, s.key); s.loaded = false; s.key = 0; }
        }
        return;
    }
    static uint64_t localRev = 0;
    static std::vector<LinuxOverlayLayer> layers;
    pthread_mutex_lock(&g_linuxOverlayLock);
    uint64_t curRev = g_linuxOverlayRev;
    if (curRev != localRev || g_linuxOverlayLayers.empty() != layers.empty()) {
        localRev = curRev;
        layers = g_linuxOverlayLayers;
    }
    pthread_mutex_unlock(&g_linuxOverlayLock);
    int n = (int)layers.size();
    if (n > 16) n = 16;
    for (int i = 0; i < n; ++i) {
        const LinuxOverlayLayer& L = layers[i];
        LinuxLoadedLayer& S = g_linuxLoaded[i];
        if (S.key != L.key || !S.loaded) {
            if (S.loaded) { surface->image_release_memory(surface->ctx, S.key); S.loaded = false; }
            uint32_t iw = 0, ih = 0;
            if (surface->image_load_memory && surface->image_load_memory(
                    surface->ctx, L.key, L.bytes.data(), L.bytes.size(), &iw, &ih) != 0) {
                S.key = L.key; S.w = iw; S.h = ih; S.loaded = true;
            } else {
                S.key = 0;
            }
        }
        if (S.loaded && surface->image_draw_memory) {
            float fx = L.x / 3840.0f * surface->width;
            float fy = L.y / 2160.0f * surface->height;
            float fw = L.w / 3840.0f * surface->width;
            float fh = L.h / 2160.0f * surface->height;
            surface->image_draw_memory(surface->ctx, S.key, fx, fy, fw, fh, 1.0f, 1.0f, 1.0f, 1.0f, 0);
        }
    }
    for (int i = n; i < 16; ++i) {
        LinuxLoadedLayer& S = g_linuxLoaded[i];
        if (S.loaded) { surface->image_release_memory(surface->ctx, S.key); S.loaded = false; S.key = 0; }
    }
}

static void* linuxSidecarThread(void*) {
    // Don't start a second sidecar if the user already runs one (lock file pid).
    char py[8192]{}, script[8192]{}, modDir[4096]{};
    snprintf(modDir, sizeof modDir, "%s", g_linuxModDirUtf8);
    snprintf(script, sizeof script, "%s/linux/gtasub_linux.py", modDir);
    const char* cand[] = { "python3", "/usr/bin/python3", "/usr/local/bin/python3", nullptr };
    pid_t pid = fork();
    if (pid == 0) {
        setsid();
        char logp[8192]{};
        snprintf(logp, sizeof logp, "%s/linux-sidecar.log", modDir);
        int fd = open(logp, O_WRONLY | O_CREAT | O_APPEND, 0644);
        if (fd >= 0) { dup2(fd, 1); dup2(fd, 2); close(fd); }
        setenv("GAMESUB_PROBE_STATE", "", 0);
        char statep[8192]{};
        snprintf(statep, sizeof statep, "%s/AudioProbe.state", modDir);
        setenv("GAMESUB_PROBE_STATE", statep, 1);
        char pidbuf[32]{};
        snprintf(pidbuf, sizeof pidbuf, "%d", (int)getppid());
        for (int i = 0; cand[i]; ++i) {
            execlp(cand[i], cand[i], "-X", "utf8", "-u", script, "--mod-dir", modDir,
                   "--parent-pid", pidbuf, (char*)nullptr);
        }
        _exit(127);
    }
    if (pid > 0) g_linuxPid = (int)pid;
    return nullptr;
}


// ---------------------------------------------------------------------------
// PengVIn typed settings (Pause -> Settings -> PengVIn -> Mods, persisted in
// .pengvin/config/<mod>.toml) mirrored into gtasub.ini so the Python sidecar
// picks changes up live.
// ---------------------------------------------------------------------------
struct LinuxPengVinSettings {
    int show_captions = 1;
    int show_police = 1;
    int show_music = 1;
    int music_en = 1;
    int music_fixed_box = 1;
    int music_box_lines = 3;
    int music_en_scroll = 1;
    int music_arc = 30;
    std::string music_side = "right";       // left / center / right
    std::string sub_side = "center";        // 电台主字幕 left / center / right
    std::string npc_side = "center";        // 路人字幕 left / center / right
    std::string en_side = "follow";         // 英文字幕 follow / left / center / right
    std::string police_extra_side = "center"; // 警用副条 left / center / right
    double hud_scale = 1.0;
    int npc_dist = 8;
    int npc_groups = 3;
    int police_extra = 1;
    int police_max_captions = 3;
    int police_cap_split = 0;
    int police_cap_x = 64;
    int police_cap_y = 1642;
    int auto_update = 0;
};
static LinuxPengVinSettings g_linuxCfg;
static pengvin_config_id_t g_cfg_id_show_captions = 0;
static pengvin_config_id_t g_cfg_id_show_police = 0;
static pengvin_config_id_t g_cfg_id_show_music = 0;
static pengvin_config_id_t g_cfg_id_music_en = 0;
static pengvin_config_id_t g_cfg_id_music_fixed_box = 0;
static pengvin_config_id_t g_cfg_id_music_box_lines = 0;
static pengvin_config_id_t g_cfg_id_music_en_scroll = 0;
static pengvin_config_id_t g_cfg_id_music_arc = 0;
static pengvin_config_id_t g_cfg_id_music_side = 0;
static pengvin_config_id_t g_cfg_id_sub_side = 0;
static pengvin_config_id_t g_cfg_id_npc_side = 0;
static pengvin_config_id_t g_cfg_id_en_side = 0;
static pengvin_config_id_t g_cfg_id_police_extra_side = 0;
static pengvin_config_id_t g_cfg_id_hud_scale = 0;
static pengvin_config_id_t g_cfg_id_npc_dist = 0;
static pengvin_config_id_t g_cfg_id_npc_groups = 0;
static pengvin_config_id_t g_cfg_id_police_extra = 0;
static pengvin_config_id_t g_cfg_id_police_max_captions = 0;
static pengvin_config_id_t g_cfg_id_police_cap_split = 0;
static pengvin_config_id_t g_cfg_id_police_cap_x = 0;
static pengvin_config_id_t g_cfg_id_police_cap_y = 0;
static pengvin_config_id_t g_cfg_id_auto_update = 0;

static std::string linuxTrim(const std::string& s) {
    size_t a = 0, b = s.size();
    while (a < b && (s[a] == ' ' || s[a] == '\t' || s[a] == '\r' || s[a] == '\n')) ++a;
    while (b > a && (s[b - 1] == ' ' || s[b - 1] == '\t' || s[b - 1] == '\r' || s[b - 1] == '\n')) --b;
    return s.substr(a, b - a);
}
static std::string linuxLower(std::string s) {
    for (char& c : s) if (c >= 'A' && c <= 'Z') c = (char)(c - 'A' + 'a');
    return s;
}
static std::string linuxIniPath() { return std::string(g_linuxModDirUtf8) + "/gtasub.ini"; }

static std::map<std::string, std::string> linuxReadIniMap() {
    std::map<std::string, std::string> out;
    std::ifstream in(linuxIniPath());
    std::string line;
    while (std::getline(in, line)) {
        std::string tr = linuxTrim(line);
        if (tr.empty() || tr[0] == '#' || tr[0] == ';' || tr[0] == '[') continue;
        size_t eq = tr.find('=');
        if (eq == std::string::npos || eq == 0) continue;
        out[linuxLower(linuxTrim(tr.substr(0, eq)))] = linuxTrim(tr.substr(eq + 1));
    }
    return out;
}
static int linuxIniInt(const std::map<std::string, std::string>& m, const char* key, int def, int lo, int hi) {
    auto it = m.find(key);
    if (it == m.end()) return def;
    try {
        size_t pos = 0;
        std::string v = it->second;
        // trim inline comment
        size_t c = v.find_first_of("#;");
        if (c != std::string::npos) v = linuxTrim(v.substr(0, c));
        int x = std::stoi(v, &pos);
        return std::max(lo, std::min(hi, x));
    } catch (...) { return def; }
}
static int linuxIniBool(const std::map<std::string, std::string>& m, const char* key, int def) {
    auto it = m.find(key);
    if (it == m.end()) return def;
    std::string v = linuxLower(linuxTrim(it->second));
    if (v == "1" || v == "true" || v == "yes" || v == "on") return 1;
    if (v == "0" || v == "false" || v == "no" || v == "off") return 0;
    return def;
}
static std::string linuxIniStr(const std::map<std::string, std::string>& m, const char* key, const char* def) {
    auto it = m.find(key);
    if (it == m.end()) return def;
    std::string v = linuxLower(linuxTrim(it->second));
    size_t c = v.find_first_of("#;");
    if (c != std::string::npos) v = linuxTrim(v.substr(0, c));
    return v.empty() ? std::string(def) : v;
}
static std::string linuxNormSide(const std::string& v, const char* def) {
    if (v == "left" || v == "0") return "left";
    if (v == "right" || v == "2") return "right";
    if (v == "center" || v == "centre" || v == "middle" || v == "1") return "center";
    return def;
}
static std::string linuxNormEnSide(const std::string& v) {
    if (v == "left" || v == "1") return "left";
    if (v == "center" || v == "centre" || v == "middle" || v == "2") return "center";
    if (v == "right" || v == "3") return "right";
    return "follow";
}
static int linuxSideIdx(const std::string& v, bool en) {
    if (en) return v == "left" ? 1 : (v == "center" ? 2 : (v == "right" ? 3 : 0));
    return v == "left" ? 0 : (v == "right" ? 2 : 1);
}
static const char* linuxSideName(int v, bool en) {
    if (en) return v == 1 ? "left" : (v == 2 ? "center" : (v == 3 ? "right" : "follow"));
    return v == 0 ? "left" : (v == 2 ? "right" : "center");
}
static double linuxIniDouble(const std::map<std::string, std::string>& m, const char* key, double def, double lo, double hi) {
    auto it = m.find(key);
    if (it == m.end()) return def;
    try {
        double x = std::stod(linuxTrim(it->second));
        if (!(x >= lo && x <= hi)) return def;
        return x;
    } catch (...) { return def; }
}
static void linuxWriteIniUpdates(const std::vector<std::pair<std::string, std::string>>& updates) {
    std::string path = linuxIniPath();
    std::vector<std::string> lines;
    {
        std::ifstream in(path);
        std::string line;
        while (std::getline(in, line)) lines.push_back(line);
    }
    std::map<std::string, std::string> rem;
    for (auto& kv : updates) rem[linuxLower(kv.first)] = kv.second;
    for (auto& ln : lines) {
        std::string tr = linuxTrim(ln);
        if (tr.empty() || tr[0] == '#' || tr[0] == ';' || tr[0] == '[') continue;
        size_t eq = tr.find('=');
        if (eq == std::string::npos || eq == 0) continue;
        std::string k = linuxLower(linuxTrim(tr.substr(0, eq)));
        auto it = rem.find(k);
        if (it != rem.end()) {
            ln = it->first + "=" + it->second;
            rem.erase(it);
        }
    }
    for (auto& kv : rem) lines.push_back(kv.first + "=" + kv.second);
    std::string tmp = path + ".tmp";
    {
        std::ofstream out(tmp, std::ios::trunc);
        if (!out) return;
        for (auto& ln : lines) out << ln << "\n";
    }
    ::rename(tmp.c_str(), path.c_str());
}
static void linuxSyncAllSettingsToIni() {
    char buf[64];
    std::vector<std::pair<std::string, std::string>> u;
    u.push_back({"show_captions", g_linuxCfg.show_captions ? "1" : "0"});
    u.push_back({"show_police", g_linuxCfg.show_police ? "1" : "0"});
    u.push_back({"show_music", g_linuxCfg.show_music ? "1" : "0"});
    u.push_back({"music_en", g_linuxCfg.music_en ? "1" : "0"});
    u.push_back({"music_fixed_box", g_linuxCfg.music_fixed_box ? "1" : "0"});
    u.push_back({"music_box_lines", std::to_string(g_linuxCfg.music_box_lines)});
    u.push_back({"music_en_scroll", g_linuxCfg.music_en_scroll ? "1" : "0"});
    u.push_back({"music_arc", std::to_string(g_linuxCfg.music_arc)});
    u.push_back({"music_side", g_linuxCfg.music_side});
    u.push_back({"sub_side", g_linuxCfg.sub_side});
    u.push_back({"npc_side", g_linuxCfg.npc_side});
    u.push_back({"en_side", g_linuxCfg.en_side});
    u.push_back({"police_extra_side", g_linuxCfg.police_extra_side});
    snprintf(buf, sizeof buf, "%.2f", g_linuxCfg.hud_scale);
    u.push_back({"hud_scale", buf});
    u.push_back({"npc_dist", std::to_string(g_linuxCfg.npc_dist)});
    u.push_back({"npc_groups", std::to_string(g_linuxCfg.npc_groups)});
    u.push_back({"police_extra", g_linuxCfg.police_extra ? "1" : "0"});
    u.push_back({"police_max_captions", std::to_string(g_linuxCfg.police_max_captions)});
    u.push_back({"police_cap_split", g_linuxCfg.police_cap_split ? "1" : "0"});
    u.push_back({"police_cap_x", std::to_string(g_linuxCfg.police_cap_x)});
    u.push_back({"police_cap_y", std::to_string(g_linuxCfg.police_cap_y)});
    u.push_back({"auto_update", g_linuxCfg.auto_update ? "1" : "0"});
    linuxWriteIniUpdates(u);
}
static void linuxCfgBoolCb(uintptr_t, pengvin_config_id_t id, bool v) {
    const char* key = nullptr;
    if (id == g_cfg_id_show_captions) { g_linuxCfg.show_captions = v ? 1 : 0; key = "show_captions"; }
    else if (id == g_cfg_id_show_police) { g_linuxCfg.show_police = v ? 1 : 0; key = "show_police"; }
    else if (id == g_cfg_id_show_music) { g_linuxCfg.show_music = v ? 1 : 0; key = "show_music"; }
    else if (id == g_cfg_id_music_en) { g_linuxCfg.music_en = v ? 1 : 0; key = "music_en"; }
    else if (id == g_cfg_id_music_fixed_box) { g_linuxCfg.music_fixed_box = v ? 1 : 0; key = "music_fixed_box"; }
    else if (id == g_cfg_id_music_en_scroll) { g_linuxCfg.music_en_scroll = v ? 1 : 0; key = "music_en_scroll"; }
    else if (id == g_cfg_id_police_extra) { g_linuxCfg.police_extra = v ? 1 : 0; key = "police_extra"; }
    else if (id == g_cfg_id_police_cap_split) { g_linuxCfg.police_cap_split = v ? 1 : 0; key = "police_cap_split"; }
    else if (id == g_cfg_id_auto_update) { g_linuxCfg.auto_update = v ? 1 : 0; key = "auto_update"; }
    if (key) linuxWriteIniUpdates({{key, v ? "1" : "0"}});
}
static void linuxCfgIntCb(uintptr_t, pengvin_config_id_t id, int64_t v) {
    if (id == g_cfg_id_music_side) { g_linuxCfg.music_side = linuxSideName((int)v, false); linuxWriteIniUpdates({{"music_side", g_linuxCfg.music_side}}); return; }
    if (id == g_cfg_id_sub_side) { g_linuxCfg.sub_side = linuxSideName((int)v, false); linuxWriteIniUpdates({{"sub_side", g_linuxCfg.sub_side}}); return; }
    if (id == g_cfg_id_npc_side) { g_linuxCfg.npc_side = linuxSideName((int)v, false); linuxWriteIniUpdates({{"npc_side", g_linuxCfg.npc_side}}); return; }
    if (id == g_cfg_id_police_extra_side) { g_linuxCfg.police_extra_side = linuxSideName((int)v, false); linuxWriteIniUpdates({{"police_extra_side", g_linuxCfg.police_extra_side}}); return; }
    if (id == g_cfg_id_en_side) { g_linuxCfg.en_side = linuxSideName((int)v, true); linuxWriteIniUpdates({{"en_side", g_linuxCfg.en_side}}); return; }
    const char* key = nullptr;
    if (id == g_cfg_id_npc_dist) { g_linuxCfg.npc_dist = (int)v; key = "npc_dist"; }
    else if (id == g_cfg_id_npc_groups) { g_linuxCfg.npc_groups = (int)v; key = "npc_groups"; }
    else if (id == g_cfg_id_police_max_captions) { g_linuxCfg.police_max_captions = (int)v; key = "police_max_captions"; }
    else if (id == g_cfg_id_police_cap_x) { g_linuxCfg.police_cap_x = (int)v; key = "police_cap_x"; }
    else if (id == g_cfg_id_police_cap_y) { g_linuxCfg.police_cap_y = (int)v; key = "police_cap_y"; }
    else if (id == g_cfg_id_music_box_lines) { g_linuxCfg.music_box_lines = (int)v; key = "music_box_lines"; }
    else if (id == g_cfg_id_music_arc) { g_linuxCfg.music_arc = (int)v; key = "music_arc"; }
    if (key) linuxWriteIniUpdates({{key, std::to_string((int)v)}});
}
static void linuxCfgFloatCb(uintptr_t, pengvin_config_id_t id, double v) {
    if (id == g_cfg_id_hud_scale) {
        g_linuxCfg.hud_scale = v;
        char buf[64];
        snprintf(buf, sizeof buf, "%.2f", v);
        linuxWriteIniUpdates({{"hud_scale", buf}});
    }
}
static void linuxCfgCheckUpdateCb(uintptr_t, pengvin_config_id_t) {
    char p[8192]{};
    snprintf(p, sizeof p, "%s/update.check", g_linuxModDirUtf8);
    FILE* f = fopen(p, "w");
    if (f) { fprintf(f, "%lld\n", (long long)time(nullptr)); fclose(f); }
}
static void linuxRegisterPengVinSettings(const pengvin_host_api_t* host) {
    auto ini = linuxReadIniMap();
    g_linuxCfg.show_captions = linuxIniBool(ini, "show_captions", 1);
    g_linuxCfg.show_police = linuxIniBool(ini, "show_police", 1);
    g_linuxCfg.show_music = linuxIniBool(ini, "show_music", 1);
    g_linuxCfg.music_en = linuxIniBool(ini, "music_en", 1);
    g_linuxCfg.music_fixed_box = linuxIniBool(ini, "music_fixed_box", 1);
    g_linuxCfg.music_box_lines = linuxIniInt(ini, "music_box_lines", 3, 1, 3);
    g_linuxCfg.music_en_scroll = linuxIniBool(ini, "music_en_scroll", 1);
    g_linuxCfg.music_arc = linuxIniInt(ini, "music_arc", 30, 0, 100);
    g_linuxCfg.music_side = linuxNormSide(linuxIniStr(ini, "music_side", "right"), "right");
    g_linuxCfg.sub_side = linuxNormSide(linuxIniStr(ini, "sub_side", "center"), "center");
    g_linuxCfg.npc_side = linuxNormSide(linuxIniStr(ini, "npc_side", "center"), "center");
    g_linuxCfg.en_side = linuxNormEnSide(linuxIniStr(ini, "en_side", "follow"));
    g_linuxCfg.police_extra_side = linuxNormSide(linuxIniStr(ini, "police_extra_side", "center"), "center");
    g_linuxCfg.hud_scale = linuxIniDouble(ini, "hud_scale", 1.0, 0.5, 2.0);
    g_linuxCfg.npc_dist = linuxIniInt(ini, "npc_dist", 8, 1, 50);
    g_linuxCfg.npc_groups = linuxIniInt(ini, "npc_groups", 3, 1, 3);
    g_linuxCfg.police_extra = linuxIniBool(ini, "police_extra", 1);
    g_linuxCfg.police_max_captions = linuxIniInt(ini, "police_max_captions", 3, 0, 3);
    g_linuxCfg.police_cap_split = linuxIniBool(ini, "police_cap_split", 0);
    g_linuxCfg.police_cap_x = linuxIniInt(ini, "police_cap_x", 64, 0, 3840);
    g_linuxCfg.police_cap_y = linuxIniInt(ini, "police_cap_y", 1642, 0, 2160);
    g_linuxCfg.auto_update = linuxIniBool(ini, "auto_update", 0);

    if (!host || !host->config.register_bool || !host->config.register_int ||
        !host->config.register_float || !host->config.register_button) return;
    const pengvin_config_api_t& api = host->config;
    g_cfg_id_show_captions = api.register_bool(api.ctx, PENGVIN_UTF8_LIT("show_captions"),
        PENGVIN_UTF8_LIT("显示字幕"), PENGVIN_UTF8_LIT("底部对白/电台口播主字幕与 NPC 路人字幕"),
        g_linuxCfg.show_captions != 0, linuxCfgBoolCb, 0);
    g_cfg_id_show_police = api.register_bool(api.ctx, PENGVIN_UTF8_LIT("show_police"),
        PENGVIN_UTF8_LIT("显示警情"), PENGVIN_UTF8_LIT("左侧警情卡与警用频道窄字幕"),
        g_linuxCfg.show_police != 0, linuxCfgBoolCb, 0);
    g_cfg_id_show_music = api.register_bool(api.ctx, PENGVIN_UTF8_LIT("show_music"),
        PENGVIN_UTF8_LIT("显示电台歌词"), PENGVIN_UTF8_LIT("右侧电台歌曲歌词"),
        g_linuxCfg.show_music != 0, linuxCfgBoolCb, 0);
    g_cfg_id_music_en = api.register_bool(api.ctx, PENGVIN_UTF8_LIT("music_en"),
        PENGVIN_UTF8_LIT("显示英文歌词"), PENGVIN_UTF8_LIT("歌词当前句下方显示英文原句（Shift+F11 快捷切换）"),
        g_linuxCfg.music_en != 0, linuxCfgBoolCb, 0);
    g_cfg_id_music_fixed_box = api.register_bool(api.ctx, PENGVIN_UTF8_LIT("music_fixed_box"),
        PENGVIN_UTF8_LIT("固定歌词框"), PENGVIN_UTF8_LIT("当前句按固定行数框排版，长句自动分页，不随换句上下跳动"),
        g_linuxCfg.music_fixed_box != 0, linuxCfgBoolCb, 0);
    g_cfg_id_music_box_lines = api.register_int(api.ctx, PENGVIN_UTF8_LIT("music_box_lines"),
        PENGVIN_UTF8_LIT("歌词框行数"), PENGVIN_UTF8_LIT("固定歌词框显示当前句的行数（1~3，默认 3）"),
        g_linuxCfg.music_box_lines, 1, 3, 1, linuxCfgIntCb, 0);
    g_cfg_id_music_en_scroll = api.register_bool(api.ctx, PENGVIN_UTF8_LIT("music_en_scroll"),
        PENGVIN_UTF8_LIT("英文长句滚动"), PENGVIN_UTF8_LIT("英文原句缩到 70% 仍放不下时横向滚动；关闭则用省略号截断"),
        g_linuxCfg.music_en_scroll != 0, linuxCfgBoolCb, 0);
    g_cfg_id_music_arc = api.register_int(api.ctx, PENGVIN_UTF8_LIT("music_arc"),
        PENGVIN_UTF8_LIT("弧形歌词强度"), PENGVIN_UTF8_LIT("竖向滚轮弧形程度 0~100（默认 30，0=关闭弧度和换句滚动动画）"),
        g_linuxCfg.music_arc, 0, 100, 5, linuxCfgIntCb, 0);
    g_cfg_id_music_side = api.register_int(api.ctx, PENGVIN_UTF8_LIT("music_side"),
        PENGVIN_UTF8_LIT("歌词面板对齐"), PENGVIN_UTF8_LIT("歌词面板贴屏幕哪边：0=左对齐 1=居中 2=右对齐（默认）"),
        linuxSideIdx(g_linuxCfg.music_side, false), 0, 2, 1, linuxCfgIntCb, 0);
    g_cfg_id_sub_side = api.register_int(api.ctx, PENGVIN_UTF8_LIT("sub_side"),
        PENGVIN_UTF8_LIT("电台字幕对齐"), PENGVIN_UTF8_LIT("电台/主字幕横向对齐：0=左对齐 1=居中（默认） 2=右对齐"),
        linuxSideIdx(g_linuxCfg.sub_side, false), 0, 2, 1, linuxCfgIntCb, 0);
    g_cfg_id_npc_side = api.register_int(api.ctx, PENGVIN_UTF8_LIT("npc_side"),
        PENGVIN_UTF8_LIT("路人字幕对齐"), PENGVIN_UTF8_LIT("路人字幕横向对齐（和电台独立）：0=左对齐 1=居中（默认） 2=右对齐"),
        linuxSideIdx(g_linuxCfg.npc_side, false), 0, 2, 1, linuxCfgIntCb, 0);
    g_cfg_id_en_side = api.register_int(api.ctx, PENGVIN_UTF8_LIT("en_side"),
        PENGVIN_UTF8_LIT("英文字幕行对齐"), PENGVIN_UTF8_LIT("英文行单独横向对齐：0=跟随中文（默认） 1=左 2=居中 3=右"),
        linuxSideIdx(g_linuxCfg.en_side, true), 0, 3, 1, linuxCfgIntCb, 0);
    g_cfg_id_police_extra_side = api.register_int(api.ctx, PENGVIN_UTF8_LIT("police_extra_side"),
        PENGVIN_UTF8_LIT("警用副条对齐"), PENGVIN_UTF8_LIT("中间上方警用副条的横向对齐：0=左对齐 1=居中（默认） 2=右对齐"),
        linuxSideIdx(g_linuxCfg.police_extra_side, false), 0, 2, 1, linuxCfgIntCb, 0);
    g_cfg_id_hud_scale = api.register_float(api.ctx, PENGVIN_UTF8_LIT("hud_scale"),
        PENGVIN_UTF8_LIT("HUD 缩放"), PENGVIN_UTF8_LIT("字幕和卡片整体缩放（0.5 ~ 2.0）"),
        g_linuxCfg.hud_scale, 0.5, 2.0, 0.05, linuxCfgFloatCb, 0);
    g_cfg_id_npc_dist = api.register_int(api.ctx, PENGVIN_UTF8_LIT("npc_dist"),
        PENGVIN_UTF8_LIT("路人字幕距离（米）"), PENGVIN_UTF8_LIT("路人说话声最远接多远"),
        g_linuxCfg.npc_dist, 1, 50, 1, linuxCfgIntCb, 0);
    g_cfg_id_npc_groups = api.register_int(api.ctx, PENGVIN_UTF8_LIT("npc_groups"),
        PENGVIN_UTF8_LIT("路人字幕组数"), PENGVIN_UTF8_LIT("同时最多显示几组路人字幕"),
        g_linuxCfg.npc_groups, 1, 3, 1, linuxCfgIntCb, 0);
    g_cfg_id_police_extra = api.register_bool(api.ctx, PENGVIN_UTF8_LIT("police_extra"),
        PENGVIN_UTF8_LIT("警用副条"), PENGVIN_UTF8_LIT("屏幕中间上方的纯文字警用副条，最多叠 3 条（默认开，和卡下窄字幕同时显示）"),
        g_linuxCfg.police_extra != 0, linuxCfgBoolCb, 0);
    g_cfg_id_police_max_captions = api.register_int(api.ctx, PENGVIN_UTF8_LIT("police_max_captions"),
        PENGVIN_UTF8_LIT("警用窄字幕条数"), PENGVIN_UTF8_LIT("警情卡下方最多同时显示几条警用频道字幕（0~3）"),
        g_linuxCfg.police_max_captions, 0, 3, 1, linuxCfgIntCb, 0);
    g_cfg_id_police_cap_split = api.register_bool(api.ctx, PENGVIN_UTF8_LIT("police_cap_split"),
        PENGVIN_UTF8_LIT("字幕与卡片分离"), PENGVIN_UTF8_LIT("把警情卡下方那条警用窄字幕拆成独立图层，位置用下面的 X/Y 单独调"),
        g_linuxCfg.police_cap_split != 0, linuxCfgBoolCb, 0);
    g_cfg_id_police_cap_x = api.register_int(api.ctx, PENGVIN_UTF8_LIT("police_cap_x"),
        PENGVIN_UTF8_LIT("分离字幕 X"), PENGVIN_UTF8_LIT("分离后的警用窄字幕横坐标（3840 画布，默认 64）"),
        g_linuxCfg.police_cap_x, 0, 3840, 10, linuxCfgIntCb, 0);
    g_cfg_id_police_cap_y = api.register_int(api.ctx, PENGVIN_UTF8_LIT("police_cap_y"),
        PENGVIN_UTF8_LIT("分离字幕 Y"), PENGVIN_UTF8_LIT("分离后的警用窄字幕纵坐标（2160 画布，默认 1642）"),
        g_linuxCfg.police_cap_y, 0, 2160, 10, linuxCfgIntCb, 0);
    g_cfg_id_auto_update = api.register_bool(api.ctx, PENGVIN_UTF8_LIT("auto_update"),
        PENGVIN_UTF8_LIT("自动检查更新"), PENGVIN_UTF8_LIT("启动时和每 6 小时检查更新源（download 后下次启动自动替换）"),
        g_linuxCfg.auto_update != 0, linuxCfgBoolCb, 0);
    api.register_button(api.ctx, PENGVIN_UTF8_LIT("check_update"),
        PENGVIN_UTF8_LIT("检查更新"), PENGVIN_UTF8_LIT("立即检查 Linux 版更新"),
        linuxCfgCheckUpdateCb, 0);

    // Pull effective (persisted PengVIn values) back and mirror into gtasub.ini.
    if (g_cfg_id_show_captions) g_linuxCfg.show_captions = api.get_bool(api.ctx, g_cfg_id_show_captions) ? 1 : 0;
    if (g_cfg_id_show_police) g_linuxCfg.show_police = api.get_bool(api.ctx, g_cfg_id_show_police) ? 1 : 0;
    if (g_cfg_id_show_music) g_linuxCfg.show_music = api.get_bool(api.ctx, g_cfg_id_show_music) ? 1 : 0;
    if (g_cfg_id_music_en) g_linuxCfg.music_en = api.get_bool(api.ctx, g_cfg_id_music_en) ? 1 : 0;
    if (g_cfg_id_music_fixed_box) g_linuxCfg.music_fixed_box = api.get_bool(api.ctx, g_cfg_id_music_fixed_box) ? 1 : 0;
    if (g_cfg_id_music_box_lines) g_linuxCfg.music_box_lines = (int)api.get_int(api.ctx, g_cfg_id_music_box_lines);
    if (g_cfg_id_music_en_scroll) g_linuxCfg.music_en_scroll = api.get_bool(api.ctx, g_cfg_id_music_en_scroll) ? 1 : 0;
    if (g_cfg_id_music_arc) g_linuxCfg.music_arc = (int)api.get_int(api.ctx, g_cfg_id_music_arc);
    if (g_cfg_id_music_side) g_linuxCfg.music_side = linuxSideName((int)api.get_int(api.ctx, g_cfg_id_music_side), false);
    if (g_cfg_id_sub_side) g_linuxCfg.sub_side = linuxSideName((int)api.get_int(api.ctx, g_cfg_id_sub_side), false);
    if (g_cfg_id_npc_side) g_linuxCfg.npc_side = linuxSideName((int)api.get_int(api.ctx, g_cfg_id_npc_side), false);
    if (g_cfg_id_en_side) g_linuxCfg.en_side = linuxSideName((int)api.get_int(api.ctx, g_cfg_id_en_side), true);
    if (g_cfg_id_police_extra_side) g_linuxCfg.police_extra_side = linuxSideName((int)api.get_int(api.ctx, g_cfg_id_police_extra_side), false);
    if (g_cfg_id_hud_scale) g_linuxCfg.hud_scale = api.get_float(api.ctx, g_cfg_id_hud_scale);
    if (g_cfg_id_npc_dist) g_linuxCfg.npc_dist = (int)api.get_int(api.ctx, g_cfg_id_npc_dist);
    if (g_cfg_id_npc_groups) g_linuxCfg.npc_groups = (int)api.get_int(api.ctx, g_cfg_id_npc_groups);
    if (g_cfg_id_police_extra) g_linuxCfg.police_extra = api.get_bool(api.ctx, g_cfg_id_police_extra) ? 1 : 0;
    if (g_cfg_id_police_max_captions) g_linuxCfg.police_max_captions = (int)api.get_int(api.ctx, g_cfg_id_police_max_captions);
    if (g_cfg_id_police_cap_split) g_linuxCfg.police_cap_split = api.get_bool(api.ctx, g_cfg_id_police_cap_split) ? 1 : 0;
    if (g_cfg_id_police_cap_x) g_linuxCfg.police_cap_x = (int)api.get_int(api.ctx, g_cfg_id_police_cap_x);
    if (g_cfg_id_police_cap_y) g_linuxCfg.police_cap_y = (int)api.get_int(api.ctx, g_cfg_id_police_cap_y);
    if (g_cfg_id_auto_update) g_linuxCfg.auto_update = api.get_bool(api.ctx, g_cfg_id_auto_update) ? 1 : 0;
    linuxSyncAllSettingsToIni();
}

// ---------------------------------------------------------------------------
// Built-in hotkeys (same defaults as the Windows native HUD, minus Shift+F8
// settings opener which PengVIn owns itself).
//   Shift+F5  layout mode (sidecar drag/zoom/reset, Ctrl+Z undo)
//   Shift+F6  demo all lanes (handled by sidecar through hotkey.queue)
//   Shift+F7  captions master switch (main/NPC + police)
//   Shift+F9  radio lyrics on/off
//   Shift+F11 English lyric line on/off
// PengVIn delivers key edges to on_key() before the title sees them; returning
// true consumes the chord.
// ---------------------------------------------------------------------------
static void linuxQueueHotkey(const char* cmd) {
    if (!cmd || !*cmd || !g_linuxModDirUtf8[0]) return;
    char p[8192]{};
    snprintf(p, sizeof p, "%s/hotkey.queue", g_linuxModDirUtf8);
    FILE* f = fopen(p, "a");
    if (!f) return;
    fprintf(f, "%s\n", cmd);
    fclose(f);
}
static bool linuxCfgSetBool(pengvin_config_id_t id, bool v) {
    if (!g_pvHost || !id || !g_pvHost->config.set_bool) return false;
    return g_pvHost->config.set_bool(g_pvHost->config.ctx, id, v);
}
static void linuxSetLayoutMode(bool on) {
    g_layoutMode = on;
    g_pvPendWheel = g_pvPendDx = g_pvPendDy = 0;
    g_layoutMouseWritten.clear();
    if (g_pvHost) {
        if (g_pvHost->input.focus) g_pvHost->input.focus(g_pvHost->input.ctx, on);
        if (g_pvHost->input.set_cursor_visible)
            g_pvHost->input.set_cursor_visible(g_pvHost->input.ctx, on);
        if (g_pvHost->input.block_title)
            g_pvHost->input.block_title(g_pvHost->input.ctx, on ? PENGVIN_BLOCK_MOUSE : 0);
    }
    linuxQueueHotkey(on ? "layout_on" : "layout_off");
    pengvin::notify(on ? "布局模式：开" : "布局模式：关");
}
static bool linuxOnMouse(uintptr_t, uint8_t buttons, int32_t dx, int32_t dy, int32_t wheel) {
    if (!g_layoutMode) return false;
    g_pvPendDx += dx;
    g_pvPendDy += dy;
    g_pvPendWheel += wheel;
    (void)buttons;
    return true;
}
static void linuxLayoutTick() {
    if (!g_layoutMode || !g_pvHost) return;
    const pengvin_host_api_t* host = g_pvHost;
    float nx = 0.5f, ny = 0.5f;
    bool has = false;
    if (host->input_more.pointer_view) {
        pengvin_pointer_view_t pv{};
        pv.size = (uint32_t)sizeof(pv);
        if (host->input_more.pointer_view(host->input_more.ctx, &pv)) {
            if (pv.flags & PENGVIN_POINTER_IN_PICTURE) {
                float l = pv.picture[0], t = pv.picture[1], r = pv.picture[2], b = pv.picture[3];
                if (r > l && b > t) {
                    nx = (pv.x - l) / (r - l);
                    ny = (pv.y - t) / (b - t);
                    has = true;
                }
            }
        }
    }
    if (!has && host->input.pointer_pos) {
        float px = 0.f, py = 0.f;
        if (host->input.pointer_pos(&px, &py)) {
            nx = px;
            ny = py;
            has = true;
        }
    }
    (void)has;
    if (nx < 0.f) nx = 0.f;
    if (nx > 1.f) nx = 1.f;
    if (ny < 0.f) ny = 0.f;
    if (ny > 1.f) ny = 1.f;
    uint32_t buttons = host->input_more.mouse_buttons
        ? host->input_more.mouse_buttons(host->input_more.ctx) : 0;
    char line[192];
    snprintf(line, sizeof line, "%u %d %d %d %.2f %.2f",
             buttons, g_pvPendWheel, g_pvPendDx, g_pvPendDy, nx * 3840.f, ny * 2160.f);
    if (g_layoutMouseWritten == line) return;
    std::string tmp = std::string(g_linuxModDirUtf8) + "/layout.mouse.tmp";
    std::string dst = std::string(g_linuxModDirUtf8) + "/layout.mouse";
    FILE* f = fopen(tmp.c_str(), "wb");
    if (!f) return;
    fprintf(f, "%s\n", line);
    fclose(f);
    if (rename(tmp.c_str(), dst.c_str()) == 0) g_layoutMouseWritten = line;
    g_pvPendDx = g_pvPendDy = g_pvPendWheel = 0;
}
static bool linuxOnKey(uintptr_t, uint8_t vk, bool down, uint16_t repeats, uint8_t modifiers) {
    if (!down || repeats || !g_pvHost) return false;
    if (vk == PENGVIN_VK_Z && (modifiers & PENGVIN_MOD_CTRL) &&
        !(modifiers & PENGVIN_MOD_ALT) && g_layoutMode) {
        linuxQueueHotkey("layout_undo");
        return true;
    }
    if ((modifiers & PENGVIN_MOD_SHIFT) == 0) return false;
    if (modifiers & (PENGVIN_MOD_CTRL | PENGVIN_MOD_ALT)) return false;
    switch (vk) {
    case PENGVIN_VK_F5:
        linuxSetLayoutMode(!g_layoutMode);
        return true;
    case PENGVIN_VK_F6:
        linuxQueueHotkey("demo");
        return true;
    case PENGVIN_VK_F7: {
        bool cur = (g_linuxCfg.show_captions || g_linuxCfg.show_police) != 0;
        linuxCfgSetBool(g_cfg_id_show_captions, !cur);
        linuxCfgSetBool(g_cfg_id_show_police, !cur);
        pengvin::notify(cur ? "字幕：关" : "字幕：开");
        return true;
    }
    case PENGVIN_VK_F9: {
        bool cur = g_linuxCfg.show_music != 0;
        linuxCfgSetBool(g_cfg_id_show_music, !cur);
        pengvin::notify(cur ? "歌词：关" : "歌词：开");
        return true;
    }
    case PENGVIN_VK_F11: {
        bool cur = g_linuxCfg.music_en != 0;
        linuxCfgSetBool(g_cfg_id_music_en, !cur);
        pengvin::notify(cur ? "英文歌词：关" : "英文歌词：开");
        return true;
    }
    default:
        break;
    }
    return false;
}

// Toast bridge: sidecar appends UTF-8 lines to <mod>/toast.queue; script thread
// drains them and calls PengVIn host->toast.
static void linuxPushToast(const char* utf8) {
    if (!utf8 || !*utf8) return;
    char p[8192]{};
    snprintf(p, sizeof p, "%s/toast.queue", g_linuxModDirUtf8);
    int fd = open(p, O_WRONLY | O_CREAT | O_APPEND, 0644);
    if (fd < 0) return;
    std::string s(utf8);
    for (char& c : s) if (c == '\n' || c == '\r') c = ' ';
    s.push_back('\n');
    (void)!write(fd, s.data(), s.size());
    close(fd);
}
static void linuxPollToasts() {
    char p[8192]{};
    snprintf(p, sizeof p, "%s/toast.queue", g_linuxModDirUtf8);
    std::ifstream in(p);
    if (!in) return;
    std::string line;
    std::vector<std::string> lines;
    while (std::getline(in, line)) if (!linuxTrim(line).empty()) lines.push_back(line);
    in.close();
    unlink(p);
    if (!g_pvHost || !g_pvHost->toast) return;
    int n = 0;
    for (auto& l : lines) {
        if (++n > 8) break;
        pengvin_utf8_t msg{reinterpret_cast<const uint8_t*>(l.data()), l.size()};
        g_pvHost->toast(g_pvHost->ctx, msg, 6000);
    }
}

// ProbeSpeech treats content already present when it first opens AudioProbe.speech
// as a previous session and skips to EOF. Create the stream files empty at load time
// (before hooks are installed) so the first live utterance is read.
static void linuxResetProbeStreams() {
    const char* names[] = { "AudioProbe.speech", "AudioProbe.lookups" };
    for (int i = 0; i < 2; ++i) {
        char p[8192]{};
        snprintf(p, sizeof p, "%s/%s", g_linuxModDirUtf8, names[i]);
        FILE* f = fopen(p, "wb");
        if (f) fclose(f);
    }
}

static void linuxStartBackgroundServices() {
    g_linuxOverlayRun = 1;
    pthread_t th{};
    if (pthread_create(&th, nullptr, linuxOverlayWatcher, nullptr) == 0) pthread_detach(th);
    if (pthread_create(&th, nullptr, linuxSidecarThread, nullptr) == 0) pthread_detach(th);
}

// Stubs used by the Windows-only launcher/diagnostic code paths (compiled out on Linux).
static void* CreateThread(void*, size_t, DWORD (*fn)(LPVOID), void* arg, DWORD, DWORD*) {
    pthread_t th{};
    auto job = new std::pair<DWORD (*)(LPVOID), void*>(fn, arg);
    auto runner = [](void* p) -> void* {
        auto* j = (std::pair<DWORD (*)(LPVOID), void*>*)p;
        if (j->first) j->first(j->second);
        delete j;
        return nullptr;
    };
    if (pthread_create(&th, nullptr, runner, job) != 0) { delete job; return nullptr; }
    pthread_detach(th);
    return (void*)1;
}
static BOOL CloseHandle(HANDLE) { return TRUE; }
