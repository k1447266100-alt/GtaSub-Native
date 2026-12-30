// AudioProbe.asi v2.1 — 双加载器探针：支持 ViceHook（原有）与 VISE 0.7.1+ C ABI
#include <windows.h>
#include <tlhelp32.h>
#include <shellapi.h>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <cmath>
#include <intrin.h>
#include <xaudio2.h>
#include "vise.h"

#pragma comment(lib, "shell32.lib")

static HMODULE g_module = nullptr;
static void (*pScriptRegister)(HMODULE, void (*)()) = nullptr;
static void (*pScriptWait)(DWORD) = nullptr;
static void (*pNativeInit)(uint64_t) = nullptr;
static void (*pNativePush64)(uint64_t) = nullptr;
static uint64_t* (*pNativeCall)() = nullptr;
static BOOL (*pNativeExists)(uint64_t) = nullptr;
static HANDLE g_instanceMutex = nullptr;
static bool g_primaryInstance = true;
static CRITICAL_SECTION g_logLock;

static const vise_host_api_v1* g_viseHost = nullptr;
static volatile LONG g_scriptStarted = 0;
static bool g_viseMode = false;
static uint64_t g_viseNativeHash = 0;
static vise_native_ctx_v1 g_viseNativeCtx{};
static volatile LONG g_viseNativeErrors = 0;

static void logLine(const char* fmt, ...) {
    wchar_t path[MAX_PATH]{};
    DWORD n = GetModuleFileNameW(g_module, path, MAX_PATH);
    if (!n || n >= MAX_PATH) return;
    wchar_t* slash = wcsrchr(path, L'\\');
    if (!slash) return;
    *slash = 0;
    wchar_t logPath[MAX_PATH]{};
    swprintf_s(logPath, MAX_PATH, L"%s\\AudioProbe.log", path);
    // native\mods\GtaSubNative.asi 的日志统一写回根 mods\AudioProbe.log，和经典入口共用一个文件
    wchar_t* modsSep = wcsrchr(path, L'\\');
    if (modsSep && _wcsicmp(modsSep + 1, L"mods") == 0) {
        *modsSep = 0;
        wchar_t* nativeSep = wcsrchr(path, L'\\');
        if (nativeSep && _wcsicmp(nativeSep + 1, L"native") == 0) {
            *nativeSep = 0;
            swprintf_s(logPath, MAX_PATH, L"%s\\mods\\AudioProbe.log", path);
        }
    }
    EnterCriticalSection(&g_logLock);
    FILE* f = nullptr;
    if (_wfopen_s(&f, logPath, L"a") == 0 && f) {
        SYSTEMTIME st{};
        GetLocalTime(&st);
        fprintf(f, "[%02d:%02d:%02d.%03d] ", st.wHour, st.wMinute, st.wSecond, st.wMilliseconds);
        va_list ap;
        va_start(ap, fmt);
        vfprintf(f, fmt, ap);
        va_end(ap);
        fputc('\n', f);
        fclose(f);
    }
    LeaveCriticalSection(&g_logLock);
}

// ---- 统一 native 调用层：ViceHook 走原导出，VISE 走 host->invoke_native ----
static void nativeInit(uint64_t hash) {
    if (g_viseMode) {
        memset(&g_viseNativeCtx, 0, sizeof(g_viseNativeCtx));
        g_viseNativeCtx.size = (uint32_t)sizeof(g_viseNativeCtx);
        g_viseNativeHash = hash;
        return;
    }
    if (pNativeInit) pNativeInit(hash);
}
static void nativePush64(uint64_t arg) {
    if (g_viseMode) {
        if (g_viseNativeCtx.arg_count < VISE_NATIVE_MAX_ARGS)
            g_viseNativeCtx.args[g_viseNativeCtx.arg_count++] = arg;
        return;
    }
    if (pNativePush64) pNativePush64(arg);
}
static uint64_t* nativeCall() {
    if (g_viseMode) {
        if (!g_viseHost || !g_viseHost->invoke_native) return nullptr;
        g_viseNativeCtx.return_count = 0;
        vise_status_t st = g_viseHost->invoke_native(g_viseHost->ctx, g_viseNativeHash, &g_viseNativeCtx);
        if (st != VISE_OK) {
            LONG n = InterlockedIncrement(&g_viseNativeErrors);
            if (n <= 20)
                logLine("VISE invoke_native fail hash=%016llx status=%d args=%u",
                        (unsigned long long)g_viseNativeHash, (int)st, g_viseNativeCtx.arg_count);
            return nullptr;
        }
        return g_viseNativeCtx.returns;
    }
    return pNativeCall ? pNativeCall() : nullptr;
}
static BOOL nativeExists(uint64_t hash) {
    if (g_viseMode) return TRUE;  // 目标构建已匹配；实际调用失败会在 nativeCall 记录
    return pNativeExists ? pNativeExists(hash) : FALSE;
}
static void scriptWaitMs(DWORD ms) {
    if (g_viseMode) {
        if (g_viseHost && g_viseHost->script_wait)
            g_viseHost->script_wait(g_viseHost->ctx, (double)ms);
        else
            Sleep(ms);
        return;
    }
    if (pScriptWait) pScriptWait(ms); else Sleep(ms);
}

static volatile LONG g_playerXBits = 0, g_playerYBits = 0, g_playerZBits = 0;
static volatile LONG g_playerValid = 0;
static void setPlayerPos(float x, float y, float z) {
    LONG b = 0;
    memcpy(&b, &x, 4); InterlockedExchange(&g_playerXBits, b);
    memcpy(&b, &y, 4); InterlockedExchange(&g_playerYBits, b);
    memcpy(&b, &z, 4); InterlockedExchange(&g_playerZBits, b);
    InterlockedExchange(&g_playerValid, 1);
}
static bool getPlayerPos(float* x, float* y, float* z) {
    if (!g_playerValid) return false;
    LONG b = InterlockedCompareExchange(&g_playerXBits, 0, 0); memcpy(x, &b, 4);
    b = InterlockedCompareExchange(&g_playerYBits, 0, 0); memcpy(y, &b, 4);
    b = InterlockedCompareExchange(&g_playerZBits, 0, 0); memcpy(z, &b, 4);
    return true;
}

// 镜头朝向（GET_GAMEPLAY_CAM_ROT 的 yaw/pitch 换成水平前向向量 fx/fy），供原生版方位聚焦判断说话人在不在正前方
static volatile LONG g_camYawBits = 0, g_camPitchBits = 0, g_camFxBits = 0, g_camFyBits = 0;
static volatile LONG g_camValid = 0;
static void setCamRot(float yawRad, float pitchRad) {
    // GET_GAMEPLAY_CAM_ROT 返回的是弧度（GTA 旋转约定：绕 Z 逆时针为正，朝东时 yaw=-π/2），直接用来算前向向量，不要再乘 deg->rad。
    // 水平前向：fx=-sin(yaw), fy=cos(yaw)（yaw=0 朝北，-90° 朝东；正 yaw 朝西）。
    // 之前写成 +sin 会把镜头方向左右镜像：面朝南北时碰巧对，面朝东西时锁到左右相反的人。
    float yaw = yawRad, pitch = pitchRad;
    float fx = -sinf(yaw) * cosf(pitch);
    float fy = cosf(yaw) * cosf(pitch);
    LONG b = 0;
    memcpy(&b, &yaw, 4); InterlockedExchange(&g_camYawBits, b);
    memcpy(&b, &pitch, 4); InterlockedExchange(&g_camPitchBits, b);
    memcpy(&b, &fx, 4); InterlockedExchange(&g_camFxBits, b);
    memcpy(&b, &fy, 4); InterlockedExchange(&g_camFyBits, b);
    InterlockedExchange(&g_camValid, 1);
}
static bool getCamRot(float* yaw, float* pitch, float* fx, float* fy) {
    if (!g_camValid) return false;
    LONG b = InterlockedCompareExchange(&g_camYawBits, 0, 0); memcpy(yaw, &b, 4);
    b = InterlockedCompareExchange(&g_camPitchBits, 0, 0); memcpy(pitch, &b, 4);
    b = InterlockedCompareExchange(&g_camFxBits, 0, 0); memcpy(fx, &b, 4);
    b = InterlockedCompareExchange(&g_camFyBits, 0, 0); memcpy(fy, &b, 4);
    return true;
}
// 查一次 GET_GAMEPLAY_CAM_ROT(2)（GTA6 构建的哈希是 0xA7D6A859FDAD2D4A，不是 GTA5 的常量），
// 返回 true 表示拿到了有效镜头角度并已更新内存里的方向。
static bool pollCamRot(uint64_t hash) {
    if (!g_viseMode && (!pNativeInit || !pNativePush64 || !pNativeCall)) return false;
    nativeInit(hash);
    nativePush64(2);
    uint64_t* rr = nativeCall();
    if (!rr) return false;
    float rx = 0, ry = 0, rz = 0;
    memcpy(&rx, &rr[0], 4);
    memcpy(&ry, (const uint8_t*)&rr[0] + 4, 4);
    memcpy(&rz, &rr[1], 4);
    // 诊断：记录原始返回与解析结果（每次聚焦前若干次），用于确认 Vector3 布局和 yaw 方向语义
    static int camDbg = 0;
    if (camDbg < 30) {
        logLine("CAMRAW#%d lo=%016llx hi=%016llx rx=%.3f ry=%.3f rz=%.3f",
                camDbg, (unsigned long long)rr[0], (unsigned long long)rr[1], rx, ry, rz);
        ++camDbg;
    }
    if (!(rx == rx && ry == ry && rz == rz) || fabsf(rx) >= 360.f || fabsf(rz) >= 720.f) return false;
    setCamRot(rz, rx);
    return true;
}
static wchar_t g_aimPath[MAX_PATH];
static wchar_t g_aimTmp[MAX_PATH];
static void initAimPaths() {
    wchar_t path[MAX_PATH]{};
    DWORD n = GetModuleFileNameW(g_module, path, MAX_PATH);
    if (!n || n >= MAX_PATH) return;
    wchar_t* slash = wcsrchr(path, L'\\');
    if (!slash) return;
    wcscpy_s(slash + 1, MAX_PATH - (slash + 1 - path), L"AudioProbe.aim");
    wcscpy_s(g_aimPath, path);
    wcscpy_s(slash + 1, MAX_PATH - (slash + 1 - path), L"AudioProbe.aim.tmp");
    wcscpy_s(g_aimTmp, path);
}
// 独立的镜头朝向小文件：聚焦按住期间只高频更新这个，不动 AudioProbe.state 里的电台时钟，避免歌词卡顿
static void writeAim() {
    float yaw = 0, pitch = 0, fx = 0, fy = 0;
    if (!getCamRot(&yaw, &pitch, &fx, &fy)) return;
    // 方向基本没变时不必每 125ms 都写文件（最多 400ms 刷一次），减少聚焦期间的磁盘写入
    static ULONGLONG lastMs = 0;
    static float lastFx = 9.f, lastFy = 9.f;
    ULONGLONG nowMs = GetTickCount64();
    if (lastMs && nowMs - lastMs < 400 &&
        fabsf(fx - lastFx) + fabsf(fy - lastFy) < 0.002f) return;
    lastMs = nowMs; lastFx = fx; lastFy = fy;
    if (!g_aimPath[0]) initAimPaths();
    if (!g_aimPath[0]) return;
    FILE* f = nullptr;
    if (_wfopen_s(&f, g_aimTmp, L"wb") == 0 && f) {
        fprintf(f, "{\"camok\":1,\"t\":%lu,\"yaw\":%.4f,\"pitch\":%.4f,\"fx\":%.6f,\"fy\":%.6f}\n",
                (unsigned long)GetTickCount(), yaw, pitch, fx, fy);
        fclose(f);
        MoveFileExW(g_aimTmp, g_aimPath, MOVEFILE_REPLACE_EXISTING);
    }
}
// 只有聚焦开启时才查镜头朝向，平时不增加任何 native 调用（C# HUD 在 GtaSub 目录写 native-focus.state）
static int readFocusCandidate(const wchar_t* fp) {
    FILE* f = nullptr;
    if (_wfopen_s(&f, fp, L"rb") != 0 || !f) return -1;   // -1: 打不开；0: off；1: on
    char buf[8]{};
    size_t got = fread(buf, 1, sizeof buf - 1, f);
    fclose(f);
    return (got >= 2 && buf[0] == 'o' && buf[1] == 'n') ? 1 : 0;
}
static bool focusFileOn() {
    static wchar_t cached[MAX_PATH]{};
    if (cached[0]) {
        int r = readFocusCandidate(cached);
        if (r >= 0) return r == 1;
        cached[0] = 0;
    }
    wchar_t path[MAX_PATH]{};
    DWORD n = GetModuleFileNameW(g_module, path, MAX_PATH);
    if (!n || n >= MAX_PATH) return false;
    wchar_t* slash = wcsrchr(path, L'\\');
    if (!slash) return false;
    slash[1] = 0;
    const wchar_t* rels[] = { L"native-focus.state", L"GtaSub\\native-focus.state", L"..\\native-focus.state" };
    for (int i = 0; i < 3; ++i) {
        wchar_t fp[MAX_PATH]{};
        wcscpy_s(fp, MAX_PATH, path);
        wcscat_s(fp, MAX_PATH, rels[i]);
        int r = readFocusCandidate(fp);
        if (r < 0) continue;
        wcscpy_s(cached, fp);
        return r == 1;
    }
    return false;
}

static void appendSpeechEvent(LONG seq, const uint32_t* s, float dist, float sx, float sy, float sz) {
    wchar_t path[MAX_PATH]{};
    DWORD n = GetModuleFileNameW(g_module, path, MAX_PATH);
    if (!n || n >= MAX_PATH) return;
    wchar_t* slash = wcsrchr(path, L'\\');
    if (!slash) return;
    wcscpy_s(slash + 1, MAX_PATH - (slash + 1 - path), L"AudioProbe.speech");
    EnterCriticalSection(&g_logLock);
    FILE* f = nullptr;
    if (_wfopen_s(&f, path, L"ab") == 0 && f) {
        fprintf(f, "{\"seq\":%ld,\"voice\":%u,\"partial\":%u,\"take\":%u,\"query\":%u,\"serial\":%u,\"dist\":%.1f,\"sx\":%.2f,\"sy\":%.2f,\"sz\":%.2f}\n", seq, s[0], s[3], s[4], s[2], s[5], dist, sx, sy, sz);
        fclose(f);
    }
    LeaveCriticalSection(&g_logLock);
}

static void appendSpeechStop(LONG stopOf, uint32_t voice, uint32_t partial, uint32_t take) {
    wchar_t path[MAX_PATH]{};
    DWORD n = GetModuleFileNameW(g_module, path, MAX_PATH);
    if (!n || n >= MAX_PATH) return;
    wchar_t* slash = wcsrchr(path, L'\\');
    if (!slash) return;
    wcscpy_s(slash + 1, MAX_PATH - (slash + 1 - path), L"AudioProbe.speech");
    EnterCriticalSection(&g_logLock);
    FILE* f = nullptr;
    if (_wfopen_s(&f, path, L"ab") == 0 && f) {
        fprintf(f, "{\"event\":\"stop\",\"stop_of\":%ld,\"voice\":%u,\"partial\":%u,\"take\":%u}\n",
                stopOf, voice, partial, take);
        fclose(f);
    }
    LeaveCriticalSection(&g_logLock);
}

static void appendSpeechMove(LONG moveOf, float dist, float sx, float sy, float sz) {
    wchar_t path[MAX_PATH]{};
    DWORD n = GetModuleFileNameW(g_module, path, MAX_PATH);
    if (!n || n >= MAX_PATH) return;
    wchar_t* slash = wcsrchr(path, L'\\');
    if (!slash) return;
    wcscpy_s(slash + 1, MAX_PATH - (slash + 1 - path), L"AudioProbe.speech");
    EnterCriticalSection(&g_logLock);
    FILE* f = nullptr;
    if (_wfopen_s(&f, path, L"ab") == 0 && f) {
        fprintf(f, "{\"event\":\"move\",\"move_of\":%ld,\"dist\":%.1f,\"sx\":%.2f,\"sy\":%.2f,\"sz\":%.2f}\n",
                moveOf, dist, sx, sy, sz);
        fclose(f);
    }
    LeaveCriticalSection(&g_logLock);
}

static bool readable(uintptr_t addr, size_t len) {
    if (!addr) return false;
    uintptr_t end = addr + len;
    if (end < addr) return false;
    uintptr_t p = addr & ~(uintptr_t)0xFFF;
    while (p < end) {
        MEMORY_BASIC_INFORMATION mbi{};
        if (!VirtualQuery((const void*)p, &mbi, sizeof mbi)) return false;
        if (mbi.State != MEM_COMMIT) return false;
        DWORD prot = mbi.Protect & 0xFF;
        if (prot == PAGE_NOACCESS || prot == PAGE_GUARD) return false;
        uintptr_t next = (uintptr_t)mbi.BaseAddress + mbi.RegionSize;
        if (next <= p) return false;
        p = next;
    }
    return true;
}

static bool matchBytes(uintptr_t base, uint32_t rva, const uint8_t* expected, size_t len, const char* name) {
    uintptr_t addr = base + rva;
    if (!readable(addr, len)) {
        logLine("pattern %-14s rva=%08x UNREADABLE", name, rva);
        return false;
    }
    bool ok = memcmp((const void*)addr, expected, len) == 0;
    logLine("pattern %-14s rva=%08x %s", name, rva, ok ? "OK" : "MISMATCH");
    return ok;
}

// ---- speech hook (base + 0x051dc3c0) ----
typedef uintptr_t (*SpeechFn)(uintptr_t component, uint32_t flags);
static SpeechFn g_speechOrig = nullptr;
static uintptr_t g_speechTarget = 0;
static volatile LONG g_hookCalls = 0;
static volatile LONG g_hookLogged = 0;

struct Key { uint32_t componentLo, voice, alt, query, partial, take; };
struct KeySeen {
    Key key;
    ULONGLONG firstSeenMs;
    ULONGLONG lastSeenMs;
    uint32_t calls;
    uint8_t used;
    uint8_t emitted;
    uint8_t stopped;
    uint8_t hasMovePos;
    LONG eventSeq;
    ULONGLONG lastMoveMs;
    float lastX, lastY, lastZ;
};
// speech 钩子被游戏调用得非常频繁（城市里可达每秒上千次），查找必须 O(1)：
// 原来每次线性扫 256 条比 6 个字段，改成 512 槽开放寻址哈希表。
static const int SPEECH_TABLE_N = 512;
static KeySeen g_last[SPEECH_TABLE_N]{};
static const ULONGLONG SPEECH_REPEAT_GAP_MS = 700;
// 语音选择函数每秒被游戏调用上千次，很多只是候选查询，根本没有真正播出来。
// 同一句必须连续存在一小段时间（多次调用）才确认进入播放，再上报给字幕层。
static const ULONGLONG SPEECH_CONFIRM_MS = 160;
// 正在说话的 NPC 会走动：定期把最新声源坐标补发给 worker，避免事件一直卡在开口时的旧位置。
static const ULONGLONG SPEECH_MOVE_INTERVAL_MS = 300;
static const uint32_t SPEECH_CONFIRM_CALLS = 3;
static inline uint32_t speechKeyHash(const Key& k) {
    const uint32_t* p = (const uint32_t*)&k;
    uint32_t h = 2166136261u;
    for (int i = 0; i < 6; ++i) { h ^= p[i]; h *= 16777619u; }
    h ^= h >> 16; h *= 0x7feb352du; h ^= h >> 15;
    return h;
}

static uint32_t audioContext(uint32_t value) {
    value *= 9;
    return (value ^ (value >> 11)) * 32769;
}

// 诊断：语音触发时扫对象附近疑似世界坐标的三元浮点，用来找声源位置字段
static void logCoordCandidates(const char* tag, uintptr_t base, size_t len, LONG seq) {
    if (!base || !readable(base, len)) return;
    unsigned char buf[1024]{};
    size_t n = len > sizeof(buf) ? sizeof(buf) : len;
    if (!ReadProcessMemory(GetCurrentProcess(), (const void*)base, buf, n, nullptr)) return;
    int printed = 0;
    for (size_t off = 0; off + 12 <= n && printed < 10; off += 4) {
        float x, y, z;
        memcpy(&x, buf + off, 4);
        memcpy(&y, buf + off + 4, 4);
        memcpy(&z, buf + off + 8, 4);
        if (x != x || y != y || z != z) continue;               // NaN
        float ax = x < 0 ? -x : x, ay = y < 0 ? -y : y, az = z < 0 ? -z : z;
        if (ax < 1e-4f || ay < 1e-4f) continue;                // 两个分量非零
        if (ax > 15000.f || ay > 15000.f || az > 3000.f) continue;
        // 过滤常见小常量（1.0 / 100.0 之类整数/近似整数）
        bool nearInt = (x == (float)(int)x) && (y == (float)(int)y) && (z == (float)(int)z);
        if (nearInt && ax < 1000.f) continue;
        logLine("COORD seq=%ld tag=%s off=0x%x x=%.3f y=%.3f z=%.3f", seq, tag, (int)off, x, y, z);
        printed++;
    }
}

static bool safeReadRaw(const void* src, void* dst, size_t len) {
    __try {
        memcpy(dst, src, len);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

static uintptr_t __cdecl speechDetour(uintptr_t component, uint32_t flags) {
    uintptr_t object = g_speechOrig(component, flags);
    LONG call = InterlockedIncrement(&g_hookCalls);
    if (object) {
        uintptr_t data = 0;
        if (safeReadRaw((const void*)(object + 0x1c8), &data, sizeof data) && data) {
            uint32_t s[6]{};
            if (safeReadRaw((const void*)(data + 0xa30), s, sizeof s)) {
                Key k{(uint32_t)component, s[0], s[1], s[2], s[3], s[4]};
                ULONGLONG now = GetTickCount64();
                bool fresh = false;
                LONG seq = 0;
                EnterCriticalSection(&g_logLock);
                const uint32_t mask = SPEECH_TABLE_N - 1;
                uint32_t start = speechKeyHash(k) & mask;
                int found = -1, firstUnused = -1;
                for (int step = 0; step < SPEECH_TABLE_N; ++step) {
                    int i = (start + step) & mask;
                    if (!g_last[i].used) { firstUnused = i; break; }
                    if (memcmp(&g_last[i].key, &k, sizeof k) == 0) { found = i; break; }
                }
                int idx = found;
                if (found >= 0) {
                    ULONGLONG prev = g_last[found].lastSeenMs;
                    // 同一句中间断档后再出现，当作下一遍：重新开始确认。
                    // 已经被 watchdog 判停后又重新调用，也要重新确认并作为新事件上报。
                    if (now - prev >= SPEECH_REPEAT_GAP_MS || g_last[found].stopped) {
                        g_last[found].firstSeenMs = now;
                        g_last[found].calls = 0;
                        g_last[found].emitted = 0;
                        g_last[found].stopped = 0;
                        g_last[found].eventSeq = 0;
                    }
                    g_last[found].lastSeenMs = now;
                    if (g_last[found].calls < 1000000u) g_last[found].calls++;
                } else {
                    int slot = firstUnused;
                    if (slot < 0) {
                        slot = 0;
                        ULONGLONG oldest = g_last[0].lastSeenMs;
                        for (int i = 1; i < SPEECH_TABLE_N; ++i)
                            if (g_last[i].lastSeenMs < oldest) { oldest = g_last[i].lastSeenMs; slot = i; }
                    }
                    g_last[slot].key = k;
                    g_last[slot].firstSeenMs = now;
                    g_last[slot].lastSeenMs = now;
                    g_last[slot].calls = 1;
                    g_last[slot].used = 1;
                    g_last[slot].emitted = 0;
                    g_last[slot].stopped = 0;
                    g_last[slot].eventSeq = 0;
                    idx = slot;
                }
                if (idx >= 0 && !g_last[idx].emitted &&
                    g_last[idx].calls >= SPEECH_CONFIRM_CALLS &&
                    now - g_last[idx].firstSeenMs >= SPEECH_CONFIRM_MS) {
                    g_last[idx].emitted = 1;
                    g_last[idx].stopped = 0;
                    fresh = true;
                }
                if (fresh) {
                    seq = InterlockedIncrement(&g_hookLogged);
                    g_last[idx].eventSeq = seq;
                }
                LONG moveSeq = 0;
                if (!fresh && idx >= 0 && g_last[idx].emitted && !g_last[idx].stopped &&
                    g_last[idx].eventSeq > 0 &&
                    now - g_last[idx].lastMoveMs >= SPEECH_MOVE_INTERVAL_MS) {
                    moveSeq = g_last[idx].eventSeq;
                }
                LeaveCriticalSection(&g_logLock);
                if (fresh) {
                    float sx = 0, sy = 0, sz = 0, dist = -1.0f;
                    float coords[3]{};
                    if (safeReadRaw((const void*)object, coords, sizeof coords)) {
                        sx = coords[0]; sy = coords[1]; sz = coords[2];
                        float px = 0, py = 0, pz = 0;
                        if (getPlayerPos(&px, &py, &pz)) {
                            float dx = sx - px, dy = sy - py, dz = sz - pz;
                            dist = sqrtf(dx * dx + dy * dy + dz * dz);
                        }
                    }
                    if (dist != dist || dist > 1000.0f) dist = -1.0f;
                    EnterCriticalSection(&g_logLock);
                    if (g_last[idx].eventSeq == seq) {
                        g_last[idx].lastMoveMs = now;
                        g_last[idx].hasMovePos = dist >= 0.0f ? 1 : 0;
                        g_last[idx].lastX = sx; g_last[idx].lastY = sy; g_last[idx].lastZ = sz;
                    }
                    ULONGLONG seen = g_last[idx].lastSeenMs - g_last[idx].firstSeenMs;
                    uint32_t callCount = g_last[idx].calls;
                    LeaveCriticalSection(&g_logLock);
                    appendSpeechEvent(seq, s, dist, sx, sy, sz);
                    if (seq <= 20000)
                        logLine("SPEECH#%ld call=%ld comp=%08x obj=%llx data=%llx voice=%08x alt=%08x query=%08x partial=%08x take=%u serial=%u ctx=%08x dist=%.1f sx=%.1f sy=%.1f sz=%.1f hold=%llu calls=%u",
                                seq, call, (uint32_t)component,
                                (unsigned long long)object, (unsigned long long)data,
                                s[0], s[1], s[2], s[3], s[4], s[5], audioContext(s[3]), dist, sx, sy, sz,
                                (unsigned long long)seen, callCount);
                } else if (moveSeq > 0) {
                    float sx = 0, sy = 0, sz = 0, dist = -1.0f;
                    float coords[3]{};
                    bool posOk = safeReadRaw((const void*)object, coords, sizeof coords);
                    if (posOk) {
                        sx = coords[0]; sy = coords[1]; sz = coords[2];
                        float px = 0, py = 0, pz = 0;
                        if (getPlayerPos(&px, &py, &pz)) {
                            float dx = sx - px, dy = sy - py, dz = sz - pz;
                            dist = sqrtf(dx * dx + dy * dy + dz * dz);
                        }
                    }
                    if (dist != dist || dist > 1000.0f) dist = -1.0f;
                    bool moved = false;
                    EnterCriticalSection(&g_logLock);
                    if (g_last[idx].eventSeq == moveSeq) {
                        if (posOk && dist >= 0.0f) {
                            float dx = sx - g_last[idx].lastX;
                            float dy = sy - g_last[idx].lastY;
                            float dz = sz - g_last[idx].lastZ;
                            moved = !g_last[idx].hasMovePos || (dx * dx + dy * dy + dz * dz) >= 0.09f;
                            g_last[idx].hasMovePos = 1;
                            g_last[idx].lastX = sx; g_last[idx].lastY = sy; g_last[idx].lastZ = sz;
                        }
                        g_last[idx].lastMoveMs = now;
                    }
                    LeaveCriticalSection(&g_logLock);
                    if (moved) appendSpeechMove(moveSeq, dist, sx, sy, sz);
                }
            }
        }
    }
    return object;
}

// 语音停止/被打断检测：语音还在播放时游戏每几毫秒就会再次调用 speech 选择函数；
// 如果某个已确认上报的语音连续一段时间不再被调用，就向 worker 发一条 stop 事件，
// 让该行字幕在 0.3 秒后收掉，而不是继续按完整台本时长挂在屏幕上。
static const ULONGLONG SPEECH_STOP_SILENCE_MS = 240;
struct SpeechStopItem { LONG stopOf; uint32_t voice, partial, take; };
static DWORD WINAPI speechStopWatchdog(LPVOID) {
    for (;;) {
        Sleep(50);
        SpeechStopItem items[32];
        int n = 0;
        ULONGLONG now = GetTickCount64();
        EnterCriticalSection(&g_logLock);
        for (int i = 0; i < SPEECH_TABLE_N; ++i) {
            if (!g_last[i].used || !g_last[i].emitted || g_last[i].stopped) continue;
            if (now - g_last[i].lastSeenMs < SPEECH_STOP_SILENCE_MS) continue;
            g_last[i].stopped = 1;
            if (n < 32 && g_last[i].eventSeq > 0) {
                items[n].stopOf = g_last[i].eventSeq;
                items[n].voice = g_last[i].key.voice;
                items[n].partial = g_last[i].key.partial;
                items[n].take = g_last[i].key.take;
                n++;
            }
        }
        LeaveCriticalSection(&g_logLock);
        for (int i = 0; i < n; ++i) {
            appendSpeechStop(items[i].stopOf, items[i].voice, items[i].partial, items[i].take);
            if (items[i].stopOf <= 20000)
                logLine("SPEECHSTOP#%ld voice=%08x partial=%08x take=%u",
                        items[i].stopOf, items[i].voice, items[i].partial, items[i].take);
        }
    }
    return 0;
}

static const uint8_t g_speechExpected[16] = {0x41,0x57,0x41,0x56,0x41,0x55,0x41,0x54,0x56,0x57,0x55,0x53,0x48,0x83,0xec,0x28};
static const uint8_t g_lookupExpected[16] = {0x56,0x57,0x53,0x48,0x83,0xec,0x20,0x44,0x89,0xc6,0x48,0x89,0xd7,0x48,0x89,0xcb};

static bool tryViseHook(uint32_t rva, void* detour, void** original,
                        const uint8_t* expected, uint32_t expectedLen) {
    if (!g_viseMode || !g_viseHost || !g_viseHost->register_hook) return false;
    vise_hook_desc_v1 desc{};
    desc.size = (uint32_t)sizeof(desc);
    desc.target_rva = rva;
    desc.detour = detour;
    desc.original = original;
    desc.expected = expected;
    desc.expected_len = expectedLen;
    vise_handle_t handle{};
    vise_status_t st = g_viseHost->register_hook(g_viseHost->ctx, &desc, &handle);
    if (st == VISE_OK) {
        logLine("VISE hook registered rva=%x handle=%u", rva, handle.id);
        return true;
    }
    logLine("VISE register_hook rva=%x failed status=%d (%s)", rva, (int)st, vise_status_name(st));
    return false;
}

static bool installSpeechHook(uintptr_t base) {
    const uint32_t rva = 0x051dc3c0;
    const size_t patchLen = 16; // 8 pushes + sub rsp,0x28
    if (tryViseHook(rva, (void*)&speechDetour, (void**)&g_speechOrig,
                    g_speechExpected, (uint32_t)sizeof(g_speechExpected))) {
        g_speechTarget = base + rva;
        static bool stopWatchStarted = false;
        if (!stopWatchStarted) {
            stopWatchStarted = true;
            HANDLE th = CreateThread(nullptr, 0, speechStopWatchdog, nullptr, 0, nullptr);
            if (th) CloseHandle(th);
        }
        return true;
    }
    uint8_t* target = (uint8_t*)(base + rva);
    if (!readable((uintptr_t)target, patchLen)) return false;
    uint8_t* tramp = (uint8_t*)VirtualAlloc(nullptr, 64, MEM_COMMIT | MEM_RESERVE, PAGE_EXECUTE_READWRITE);
    if (!tramp) return false;
    memcpy(tramp, target, patchLen);
    // absolute jump back to target+patchLen
    uintptr_t back = (uintptr_t)target + patchLen;
    uint8_t* p = tramp + patchLen;
    p[0] = 0xFF; p[1] = 0x25; p[2] = 0; p[3] = 0; p[4] = 0; p[5] = 0;
    memcpy(p + 6, &back, 8);
    g_speechOrig = (SpeechFn)tramp;
    g_speechTarget = (uintptr_t)target;

    DWORD old = 0;
    if (!VirtualProtect(target, patchLen, PAGE_EXECUTE_READWRITE, &old)) return false;
    // mov rax, detour; jmp rax; nops
    uint8_t patch[16];
    patch[0] = 0x48; patch[1] = 0xB8;
    uintptr_t detour = (uintptr_t)&speechDetour;
    memcpy(patch + 2, &detour, 8);
    patch[10] = 0xFF; patch[11] = 0xE0;
    for (size_t i = 12; i < patchLen; ++i) patch[i] = 0x90;
    memcpy(target, patch, patchLen);
    FlushInstructionCache(GetCurrentProcess(), target, patchLen);
    VirtualProtect(target, patchLen, old, &old);
    static bool stopWatchStarted = false;
    if (!stopWatchStarted) {
        stopWatchStarted = true;
        HANDLE th = CreateThread(nullptr, 0, speechStopWatchdog, nullptr, 0, nullptr);
        if (th) CloseHandle(th);
    }
    return true;
}

// ---- loudness diagnostic hook (base + 0x0072D840) ----
// 只读诊断：记录游戏语音响度函数返回的 dB、对象 +0x2B0 状态字节和距离。
// 必须在 ASI 同目录放 AudioProbe.loudness.enable 才安装，避免影响常规探针。
typedef float (*LoudnessFn)(uintptr_t object);
static LoudnessFn g_loudnessOrig = nullptr;
static volatile LONG g_loudnessCalls = 0;
static volatile LONG g_loudnessLogged = 0;

static bool loudnessDiagEnabled() {
    wchar_t path[MAX_PATH]{};
    DWORD n = GetModuleFileNameW(g_module, path, MAX_PATH);
    if (!n || n >= MAX_PATH) return false;
    wchar_t* slash = wcsrchr(path, L'\\');
    if (!slash) return false;
    wcscpy_s(slash + 1, MAX_PATH - (slash + 1 - path), L"AudioProbe.loudness.enable");
    DWORD attr = GetFileAttributesW(path);
    return attr != INVALID_FILE_ATTRIBUTES && !(attr & FILE_ATTRIBUTE_DIRECTORY);
}

static void appendLoudnessEvent(LONG seq, uintptr_t object, uintptr_t audio,
                                float db, uint8_t flags, float dist,
                                float sx, float sy, float sz) {
    wchar_t path[MAX_PATH]{};
    DWORD n = GetModuleFileNameW(g_module, path, MAX_PATH);
    if (!n || n >= MAX_PATH) return;
    wchar_t* slash = wcsrchr(path, L'\\');
    if (!slash) return;
    wcscpy_s(slash + 1, MAX_PATH - (slash + 1 - path), L"AudioProbe.loudness.jsonl");
    EnterCriticalSection(&g_logLock);
    FILE* f = nullptr;
    if (_wfopen_s(&f, path, L"ab") == 0 && f) {
        fprintf(f,
                "{\"t\":%llu,\"seq\":%ld,\"calls\":%ld,\"obj\":\"0x%llx\",\"data\":\"0x%llx\","
                "\"db\":%.4f,\"b2b\":%u,\"dist\":%.2f,\"x\":%.3f,\"y\":%.3f,\"z\":%.3f}\n",
                (unsigned long long)GetTickCount64(), seq, g_loudnessCalls,
                (unsigned long long)object, (unsigned long long)audio,
                db, (unsigned)flags, dist, sx, sy, sz);
        fclose(f);
    }
    LeaveCriticalSection(&g_logLock);
}

static float loudnessDetour(uintptr_t object) {
    float db = g_loudnessOrig(object);
    InterlockedIncrement(&g_loudnessCalls);

    // 该函数可能在音频线程上高频调用。诊断文件默认 200ms 最多一行；
    // 不做任何拦截、返回值修改或字幕状态写入。
    static volatile LONG64 s_lastLogMs = 0;
    ULONGLONG nowMs = GetTickCount64();
    LONG64 prevMs = InterlockedCompareExchange64(&s_lastLogMs, 0, 0);
    if (prevMs != 0 && nowMs - (ULONGLONG)prevMs < 200) return db;
    InterlockedExchange64(&s_lastLogMs, (LONG64)nowMs);

    uint8_t flags = 0;
    uintptr_t audio = 0;
    float coords[3]{};
    bool hasFlags = safeReadRaw((const void*)(object + 0x2b0), &flags, sizeof flags);
    bool hasAudio = safeReadRaw((const void*)(object + 0x1c8), &audio, sizeof audio);
    bool hasPos = safeReadRaw((const void*)object, coords, sizeof coords);

    float sx = 0, sy = 0, sz = 0, dist = -1.0f;
    if (hasPos) {
        sx = coords[0]; sy = coords[1]; sz = coords[2];
        if (sx == sx && sy == sy && sz == sz && fabsf(sx) < 20000.f &&
            fabsf(sy) < 20000.f && fabsf(sz) < 3000.f) {
            float px = 0, py = 0, pz = 0;
            if (getPlayerPos(&px, &py, &pz)) {
                float dx = sx - px, dy = sy - py, dz = sz - pz;
                dist = sqrtf(dx * dx + dy * dy + dz * dz);
                if (dist > 1000.f) dist = -1.0f;
            }
        } else {
            hasPos = false;
        }
    }

    LONG seq = InterlockedIncrement(&g_loudnessLogged);
    appendLoudnessEvent(seq, object, hasAudio ? audio : 0, db,
                        hasFlags ? flags : 0xFF, dist,
                        hasPos ? sx : 0.f, hasPos ? sy : 0.f, hasPos ? sz : 0.f);
    if (seq <= 100) {
        logLine("LOUD#%ld db=%.2f b2b=%02x dist=%.1f obj=%llx data=%llx",
                seq, db, hasFlags ? flags : 0xFF, dist,
                (unsigned long long)object, (unsigned long long)(hasAudio ? audio : 0));
    }
    return db;
}

static bool installLoudnessHook(uintptr_t base) {
    const uint32_t rva = 0x0072D840;
    const size_t patchLen = 49; // 完整复制到 call [rax+0x78] 之前，均为寄存器/栈指令，无 RIP 相对位移
    static const uint8_t expected[patchLen] = {
        0x56,
        0x48,0x83,0xEC,0x70,
        0xC5,0x78,0x29,0x44,0x24,0x60,
        0xC5,0xF8,0x29,0x7C,0x24,0x50,
        0xC5,0xF8,0x29,0x74,0x24,0x40,
        0x48,0x89,0xCE,
        0x48,0x8B,0x89,0xC8,0x01,0x00,0x00,
        0x48,0x8D,0x54,0x24,0x30,
        0xC5,0xF8,0x28,0x06,
        0xC5,0xF8,0x29,0x02,
        0x48,0x8B,0x01
    };
    uint8_t* target = (uint8_t*)(base + rva);
    if (!matchBytes(base, rva, expected, patchLen, "loudness")) return false;

    uint8_t* tramp = (uint8_t*)VirtualAlloc(nullptr, 128, MEM_COMMIT | MEM_RESERVE,
                                           PAGE_EXECUTE_READWRITE);
    if (!tramp) return false;
    memcpy(tramp, target, patchLen);
    uintptr_t back = (uintptr_t)target + patchLen;
    uint8_t* p = tramp + patchLen;
    p[0] = 0xFF; p[1] = 0x25; p[2] = 0; p[3] = 0; p[4] = 0; p[5] = 0;
    memcpy(p + 6, &back, 8);
    g_loudnessOrig = (LoudnessFn)tramp;

    DWORD oldProtect = 0;
    if (!VirtualProtect(target, patchLen, PAGE_EXECUTE_READWRITE, &oldProtect)) return false;
    uint8_t patch[patchLen];
    patch[0] = 0x48; patch[1] = 0xB8;
    uintptr_t detour = (uintptr_t)&loudnessDetour;
    memcpy(patch + 2, &detour, 8);
    patch[10] = 0xFF; patch[11] = 0xE0;
    for (size_t i = 12; i < patchLen; ++i) patch[i] = 0x90;
    memcpy(target, patch, patchLen);
    FlushInstructionCache(GetCurrentProcess(), target, patchLen);
    VirtualProtect(target, patchLen, oldProtect, &oldProtect);
    return true;
}

// ---- lookup hook (base + 0x04fffb00, FindStream) ----
typedef int (*LookupFn)(const uint32_t* header, const uint32_t* entries, uint32_t hash);
static LookupFn g_lookupOrig = nullptr;
static volatile LONG g_lookupCalls = 0;
static volatile LONG g_lookupLogged = 0;
static volatile LONG g_lookupStdLogged = 0;
static volatile LONG g_inRadio = 0;
static uint32_t g_lookupSeen[2048]{};
static volatile LONG g_lookupSeenCount = 0;
struct StemEvent { LONG tick; uint32_t stream; uint32_t sig; };
static StemEvent g_stems[32]{};
static volatile LONG g_stemCount = 0;
static volatile LONG g_probeTick = 0;

static void pushStem(uint32_t stream, uint32_t sig) {
    LONG tk = g_probeTick;
    EnterCriticalSection(&g_logLock);
    LONG n = g_stemCount;
    for (LONG i = 0; i < n && i < 32; ++i) {
        if (g_stems[i].stream == stream && g_stems[i].sig == sig) {
            g_stems[i].tick = tk;
            LeaveCriticalSection(&g_logLock);
            return;
        }
    }
    LONG slot = n < 32 ? n : (n & 31);
    g_stems[slot].tick = tk;
    g_stems[slot].stream = stream;
    g_stems[slot].sig = sig;
    g_stemCount = n + 1;
    LeaveCriticalSection(&g_logLock);
}

static uintptr_t g_gameBase = 0;
#include "dispatch_banks.h"

static bool isDispatchBankSig(uint32_t cnt, uint32_t size, uint32_t minHash) {
    size_t lo = 0, hi = sizeof(g_dispatchBankSigs) / sizeof(g_dispatchBankSigs[0]);
    while (lo < hi) {
        size_t mid = (lo + hi) >> 1;
        const DispatchBankSig& s = g_dispatchBankSigs[mid];
        if (s.cnt < cnt || (s.cnt == cnt && (s.size < size || (s.size == size && s.minHash < minHash)))) lo = mid + 1;
        else hi = mid;
    }
    if (lo >= sizeof(g_dispatchBankSigs) / sizeof(g_dispatchBankSigs[0])) return false;
    const DispatchBankSig& s = g_dispatchBankSigs[lo];
    return s.cnt == cnt && s.size == size && s.minHash == minHash;
}

// 通道是否真正在出声：active mask 点亮 + 游标格式合法 + 采样数/采样率/声道数有效（与电台扫描同判据）
static bool channelCursorPlaying(uintptr_t base, unsigned ch, uint32_t* posOut, uint32_t* rateOut, uint32_t* chnOut) {
    const uint32_t ACTIVE_MASK = 0x09aeb630, CURSORS = ACTIVE_MASK + 0x23a8;
    struct { uint32_t reserved, samples, levels, format; } cursor{};
    if (!ReadProcessMemory(GetCurrentProcess(), (const void*)(base + CURSORS + (uintptr_t)ch * 16),
                           &cursor, sizeof cursor, nullptr))
        return false;
    if (cursor.samples == 0xFFFFFFFF || !(cursor.format & (1u << 19))) return false;
    unsigned rate = cursor.format & 0xffff, channels = (cursor.format >> 16) & 3;
    if (!cursor.samples || !channels || rate < 8000) return false;
    uint32_t pos = (uint32_t)((uint64_t)cursor.samples * 1000 / (rate * channels));
    if (posOut) *posOut = pos;
    if (rateOut) *rateOut = rate;
    if (chnOut) *chnOut = channels;
    return true;
}

// 通道对象只被解码/预读占用时（+0x24=0x100, +0x60=NULL, +0x08=-1）不会真正出声；
// 被语音播放系统接管后 +0x24 置 0x10000，实际出声也可能是 0x20100/0x40100，
// 同时 +0x60 指向绑定对象、+0x08 分配句柄（游标推进由调用方二次确认）。
// 调度字幕必须等通道进入“已绑定播放”状态才确认，避免后台预读误报。
static bool channelVoiceBound(uintptr_t obj, uint32_t* stateOut = nullptr) {
    uint64_t link = 0, owner = 0;
    uint32_t state = 0;
    if (!ReadProcessMemory(GetCurrentProcess(), (const void*)(obj + 0x08), &link, sizeof link, nullptr) ||
        !ReadProcessMemory(GetCurrentProcess(), (const void*)(obj + 0x24), &state, sizeof state, nullptr) ||
        !ReadProcessMemory(GetCurrentProcess(), (const void*)(obj + 0x60), &owner, sizeof owner, nullptr))
        return false;
    if (stateOut) *stateOut = state;
    return (uint16_t)(link & 0xffff) != 0xffff && (state & 0x70000u) != 0 && owner != 0;
}

static bool dispatchActiveInWavePool(const uint32_t* header, uint32_t h2, uint32_t h3, uint32_t h4) {
    uintptr_t base = g_gameBase;
    if (!base) return false;
    const uint32_t WAVE_POOL = 0x09af29f8, ACTIVE_MASK = 0x09aeb630;
    const uint32_t BANK_POOL = 0x0a9246e8, BANK_STRIDE = 0x868;
    struct WavePool { uintptr_t objects; uint32_t capacity, stride; } pool{};
    if (!ReadProcessMemory(GetCurrentProcess(), (const void*)(base + WAVE_POOL), &pool, sizeof pool, nullptr) ||
        !pool.objects || !pool.capacity || pool.capacity > 1280 || pool.stride < 0xc0 || pool.stride > 0x10000)
        return false;
    uintptr_t banks = 0;
    if (!ReadProcessMemory(GetCurrentProcess(), (const void*)(base + BANK_POOL), &banks, sizeof banks, nullptr) || !banks)
        return false;
    const unsigned chunks = (pool.capacity + 31) / 32;
    uint32_t mask[40]{};
    if (chunks > 40 ||
        !ReadProcessMemory(GetCurrentProcess(), (const void*)(base + ACTIVE_MASK), mask, chunks * sizeof(uint32_t), nullptr))
        return false;
    for (unsigned ch = 0; ch < pool.capacity; ++ch) {
        if (!(mask[ch / 32] & (1u << (ch % 32)))) continue;
        if (!channelCursorPlaying(base, ch, nullptr, nullptr, nullptr)) continue;
        const uintptr_t obj = pool.objects + (uintptr_t)ch * pool.stride;
        if (!channelVoiceBound(obj)) continue;
        uint16_t pair[2]{};
        if (!ReadProcessMemory(GetCurrentProcess(), (const void*)(obj + 0x68),
                               pair, sizeof pair, nullptr) || pair[0] > 0x7fff)
            continue;
        uintptr_t resource = 0, directory = 0;
        if (!ReadProcessMemory(GetCurrentProcess(), (const void*)(banks + (uintptr_t)pair[0] * BANK_STRIDE + 8),
                               &resource, sizeof resource, nullptr) || !resource ||
            !ReadProcessMemory(GetCurrentProcess(), (const void*)(resource + 0x30), &directory, sizeof directory, nullptr) ||
            !directory)
            continue;
        if (directory == (uintptr_t)header) return true;
        uint32_t hh[6]{};
        if (ReadProcessMemory(GetCurrentProcess(), (const void*)directory, hh, sizeof hh, nullptr) &&
            hh[0] == 0x54414441 && hh[2] == h2 && hh[3] == h3 && hh[4] == h4)
            return true;
    }
    return false;
}

// 读取音频库目录头的完整强签名：count,size,values[0],values[mid],values[last],after1,after2。
// 部分新警员库的 (count,size,minHash) 完全相同，必须用后四项区分。
static bool readBankKey(const void* header, uint32_t out[7]) {
    if (!header || !out) return false;
    uint32_t head[4]{};
    if (!safeReadRaw(header, head, sizeof head)) return false;
    uint32_t count = head[2], size = head[3];
    if (!count || count > 65535 || size < 24 + count * 4) return false;
    const uint8_t* p = (const uint8_t*)header;
    uint32_t v0 = 0, vmid = 0, vlast = 0, extra1 = 0, extra2 = 0;
    if (!safeReadRaw(p + 16, &v0, sizeof v0) ||
        !safeReadRaw(p + 16 + (size_t)(count / 2) * 4, &vmid, sizeof vmid) ||
        !safeReadRaw(p + 16 + (size_t)(count - 1) * 4, &vlast, sizeof vlast) ||
        !safeReadRaw(p + 16 + (size_t)count * 4, &extra1, sizeof extra1) ||
        !safeReadRaw(p + 16 + (size_t)count * 4 + 4, &extra2, sizeof extra2)) return false;
    out[0] = count; out[1] = size; out[2] = v0; out[3] = vmid; out[4] = vlast;
    out[5] = extra1; out[6] = extra2;
    return true;
}

// 后台 lookup 可能只是预读；只有扫描到该调度音频库真正占用了出声通道，才写 play 确认给 Python。
struct PendingDispatch {
    uint32_t h2, h3, h4, kmid, klast, ke1, ke2, hash;
    int idx;
    LONG tick;
    bool used;
};
static PendingDispatch g_pendingDispatch[256]{};
static volatile LONG g_pendingDispatchSeq = 0;

static void rememberDispatchLookup(const uint32_t* bh, uint32_t hash, int idx, LONG tick) {
    EnterCriticalSection(&g_logLock);
    LONG slot = InterlockedIncrement(&g_pendingDispatchSeq) & 255;
    g_pendingDispatch[slot] = PendingDispatch{bh[2], bh[3], bh[4], bh[6], bh[7], bh[8], bh[9], hash, idx, tick, false};
    LeaveCriticalSection(&g_logLock);
}

static bool takePendingDispatch(const uint32_t* bh, LONG tick, PendingDispatch* out) {
    EnterCriticalSection(&g_logLock);
    uint32_t h2 = bh[2], h3 = bh[3], h4 = bh[4];
    uint32_t kmid = bh[6], klast = bh[7], ke1 = bh[8], ke2 = bh[9];
    bool wantFull = (kmid || klast || ke1 || ke2);
    int best = -1;
    LONG bestScore = -1;
    for (int i = 0; i < 256; ++i) {
        const PendingDispatch& p = g_pendingDispatch[i];
        if (p.used || !p.hash || p.h2 != h2 || p.h3 != h3 || p.h4 != h4) continue;
        bool pFull = (p.kmid || p.klast || p.ke1 || p.ke2);
        if (wantFull || pFull) {
            if (!wantFull || !pFull || p.kmid != kmid || p.klast != klast ||
                p.ke1 != ke1 || p.ke2 != ke2) continue;
        }
        LONG age = tick - p.tick;
        if (age < 0 || age > 1200) continue; // 10 分钟内的预读记录都保留关联可能
        LONG score = 1200 - age;
        if (score > bestScore) { bestScore = score; best = i; }
    }
    bool ok = false;
    if (best >= 0) {
        *out = g_pendingDispatch[best];
        g_pendingDispatch[best].used = true;
        ok = true;
    }
    LeaveCriticalSection(&g_logLock);
    return ok;
}

// 没有待确认的调度预读记录时，scanDispatchChannels 扫完也确认不了任何播放，直接跳过
static bool hasPendingDispatch(LONG tick) {
    EnterCriticalSection(&g_logLock);
    bool found = false;
    for (int i = 0; i < 256; ++i) {
        const PendingDispatch& p = g_pendingDispatch[i];
        if (p.used || !p.hash) continue;
        LONG age = tick - p.tick;
        if (age >= 0 && age <= 1200) { found = true; break; }
    }
    LeaveCriticalSection(&g_logLock);
    return found;
}

struct LookupSeen { uint32_t h0, h2, h3, h4, kmid, klast, ke1, ke2, hash; int idx; LONG tick; };
static LookupSeen g_blSeen[2048]{};
static LONG g_blNext = 0;
static volatile LONG g_blLogged = 0;
static bool appendLookupLog(const uint32_t* h, uint32_t hash, int idx, bool active, uint32_t callerRva) {
    wchar_t path[MAX_PATH]{};
    DWORD n = GetModuleFileNameW(g_module, path, MAX_PATH);
    if (!n || n >= MAX_PATH) return false;
    wchar_t* slash = wcsrchr(path, L'\\');
    if (!slash) return false;
    wcscpy_s(slash + 1, MAX_PATH - (slash + 1 - path), L"AudioProbe.lookups");
    bool wrote = false;
    EnterCriticalSection(&g_logLock);
    LONG tk = g_probeTick;
    LONG cnt = g_blNext < 2048 ? g_blNext : 2048;
    bool recent = false;
    for (LONG i = 0; i < cnt; ++i) {
        LookupSeen& s = g_blSeen[i];
        if (s.h0 == h[0] && s.h2 == h[2] && s.h3 == h[3] && s.h4 == h[4] &&
            s.kmid == h[6] && s.klast == h[7] && s.ke1 == h[8] && s.ke2 == h[9] &&
            s.hash == hash && s.idx == idx) {
            recent = (tk - s.tick) <= 4;
            s.tick = tk;
            break;
        }
    }
    if (!recent) {
        LONG slot = g_blNext & 2047;
        g_blSeen[slot] = LookupSeen{h[0], h[2], h[3], h[4], h[6], h[7], h[8], h[9], hash, idx, tk};
        g_blNext++;
        FILE* f = nullptr;
        if (_wfopen_s(&f, path, L"ab") == 0 && f) {
            fprintf(f, "{\"ev\":\"lookup\",\"tick\":%ld,\"h\":[%u,%u,%u,%u,%u,%u,%u,%u,%u,%u],\"hash\":%u,\"idx\":%d,\"act\":%d,\"rva\":%u}\n",
                    tk, h[0], h[1], h[2], h[3], h[4], h[5], h[6], h[7], h[8], h[9],
                    hash, idx, active ? 1 : 0, callerRva);
            fclose(f);
            InterlockedIncrement(&g_blLogged);
            wrote = true;
        }
    }
    LeaveCriticalSection(&g_logLock);
    return wrote;
}

static void appendDispatchPlayLog(const uint32_t* bh, const PendingDispatch& p, unsigned ch,
                                  unsigned pairBank, unsigned pairIdx, uint32_t pos, uint32_t rate,
                                  uint32_t chn, LONG tick, LONG age, uint32_t objState) {
    wchar_t path[MAX_PATH]{};
    DWORD n = GetModuleFileNameW(g_module, path, MAX_PATH);
    if (!n || n >= MAX_PATH) return;
    wchar_t* slash = wcsrchr(path, L'\\');
    if (!slash) return;
    wcscpy_s(slash + 1, MAX_PATH - (slash + 1 - path), L"AudioProbe.lookups");
    EnterCriticalSection(&g_logLock);
    FILE* f = nullptr;
    if (_wfopen_s(&f, path, L"ab") == 0 && f) {
        fprintf(f, "{\"ev\":\"play\",\"tick\":%ld,\"h\":[%u,%u,%u,%u,%u,%u,%u,%u,%u,%u],\"hash\":%u,\"idx\":%d,"
                   "\"ch\":%u,\"cbank\":%u,\"cidx\":%u,\"pos\":%u,\"rate\":%u,\"chn\":%u,\"age\":%ld,\"st\":%u}\n",
                tick, bh[0], bh[1], bh[2], bh[3], bh[4], bh[5], bh[6], bh[7], bh[8], bh[9], p.hash, p.idx,
                ch, pairBank, pairIdx, pos, rate, chn, age, objState);
        fclose(f);
    }
    LeaveCriticalSection(&g_logLock);
}

static int __cdecl lookupDetour(const uint32_t* header, const uint32_t* entries, uint32_t hash) {
    int result = g_lookupOrig(header, entries, hash);
    LONG call = InterlockedIncrement(&g_lookupCalls);
    if (result < 0 || !hash || !header) return result;
    uint32_t h[14]{};
    if (!safeReadRaw(header, h, 6 * sizeof(uint32_t))) return result;
    if ((h[0] == 0x54414441 || h[0] == 0x41444154) &&
        isDispatchBankSig(h[2], h[3], h[4])) {
        uintptr_t ret = (uintptr_t)_ReturnAddress();
        uint32_t rva = (g_gameBase && ret > g_gameBase && ret - g_gameBase < 0x20000000ULL)
                           ? (uint32_t)(ret - g_gameBase) : 0;
        bool active = dispatchActiveInWavePool(header, h[2], h[3], h[4]);
        LONG tk = InterlockedCompareExchange(&g_probeTick, 0, 0);
        uint32_t dh[10]{};
        memcpy(dh, h, 6 * sizeof(uint32_t));
        uint32_t key[7]{};
        if (readBankKey(header, key)) {
            dh[6] = key[3]; dh[7] = key[4]; dh[8] = key[5]; dh[9] = key[6];
        }
        if (appendLookupLog(dh, hash, result, active, rva))
            rememberDispatchLookup(dh, hash, result, tk);
    }
    uint32_t h14[14]{};
    bool have14 = safeReadRaw(header, h14, sizeof h14);
    size_t need = 6;
    if (have14 && h[0] == 0x54414441 && h[1] == 0xff250001 && h[2] == 2 &&
        (h[3] == 64 || h[3] == 72)) {
        memcpy(h, h14, sizeof h14);
        need = 14;
    }
    if (need == 14 && h[0] == 0x54414441 && h[1] == 0xff250001 && h[2] == 2 &&
        (h[3] == 64 || h[3] == 72) && (h[11] >> 24) == 0x48 && (h[13] >> 24) == 0x55) {
        pushStem(h[9] & 0x1fffffff, h[5] ^ h[7] ^ h[12] ^ h[13]);
    }
    bool standard = (h[0] == 0x54414441 && h[1] == 0xff020001);
    bool want = standard ? (g_lookupStdLogged < 40) : (g_inRadio && g_lookupLogged < 20000);
    if (want) {
        bool seen = false;
        LONG n = g_lookupSeenCount < 2048 ? g_lookupSeenCount : 2048;
        for (LONG i = 0; i < n; ++i)
            if (g_lookupSeen[i] == hash) { seen = true; break; }
        if (!seen) {
            LONG slot = g_lookupSeenCount < 2048 ? g_lookupSeenCount : (call & 2047);
            g_lookupSeen[slot] = hash;
            if (g_lookupSeenCount < 2048) InterlockedIncrement(&g_lookupSeenCount);
            if (standard) InterlockedIncrement(&g_lookupStdLogged);
            else InterlockedIncrement(&g_lookupLogged);
            if (need == 14)
                logLine("LOOKUPRADIO#%ld call=%ld hash=%08x idx=%d hdr=%08x,%08x,%08x,%08x,%08x,%08x,%08x,%08x,%08x,%08x,%08x,%08x,%08x,%08x",
                        g_lookupLogged, call, hash, result, h[0], h[1], h[2], h[3], h[4], h[5],
                        h[6], h[7], h[8], h[9], h[10], h[11], h[12], h[13]);
            else
                logLine("LOOKUPRADIO#%ld call=%ld hash=%08x idx=%d hdr=%08x,%08x,%08x,%08x,%08x,%08x",
                        g_lookupLogged, call, hash, result, h[0], h[1], h[2], h[3], h[4], h[5]);
        }
    }
    return result;
}

static bool installLookupHook(uintptr_t base) {
    const uint32_t rva = 0x04fffb00;
    const size_t patchLen = 16; // push; push; push; sub rsp,20; mov r9d(?), mov rdi,rdx; mov rcx,r9
    if (tryViseHook(rva, (void*)&lookupDetour, (void**)&g_lookupOrig,
                    g_lookupExpected, (uint32_t)sizeof(g_lookupExpected))) {
        return true;
    }
    uint8_t* target = (uint8_t*)(base + rva);
    if (!readable((uintptr_t)target, patchLen)) return false;
    uint8_t* tramp = (uint8_t*)VirtualAlloc(nullptr, 64, MEM_COMMIT | MEM_RESERVE, PAGE_EXECUTE_READWRITE);
    if (!tramp) return false;
    memcpy(tramp, target, patchLen);
    uintptr_t back = (uintptr_t)target + patchLen;
    uint8_t* p = tramp + patchLen;
    p[0] = 0xFF; p[1] = 0x25; p[2] = 0; p[3] = 0; p[4] = 0; p[5] = 0;
    memcpy(p + 6, &back, 8);
    g_lookupOrig = (LookupFn)tramp;
    DWORD old = 0;
    if (!VirtualProtect(target, patchLen, PAGE_EXECUTE_READWRITE, &old)) return false;
    uint8_t patch[16];
    patch[0] = 0x48; patch[1] = 0xB8;
    uintptr_t detour = (uintptr_t)&lookupDetour;
    memcpy(patch + 2, &detour, 8);
    patch[10] = 0xFF; patch[11] = 0xE0;
    for (size_t i = 12; i < patchLen; ++i) patch[i] = 0x90;
    memcpy(target, patch, patchLen);
    FlushInstructionCache(GetCurrentProcess(), target, patchLen);
    VirtualProtect(target, patchLen, old, &old);
    return true;
}

static bool readMem(uintptr_t addr, void* out, size_t len) {
    if (!addr || !readable(addr, len)) return false;
    return ReadProcessMemory(GetCurrentProcess(), (const void*)addr, out, len, nullptr) != 0;
}

static volatile LONG g_liveStation = 0;
struct RadioWatch {
    uint32_t stream = 0, signature = 0;
    uint16_t bank = 0xFFFF, index = 0;
    uint32_t lastPos = 0;
    uint64_t lastTick = 0;
    bool active = false;
    bool bound = false;
};
static RadioWatch g_radioWatch[1280];

static bool readMemRaw(uintptr_t addr, void* out, size_t len) {
    if (!addr) return false;
    return ReadProcessMemory(GetCurrentProcess(), (const void*)addr, out, len, nullptr) != 0;
}

struct DispatchWatch {
    uint32_t h2 = 0, h3 = 0, h4 = 0, kmid = 0, klast = 0, ke1 = 0, ke2 = 0, lastPos = 0;
    uint16_t bank = 0xFFFF, idx = 0;
    bool active = false;
    bool confirmed = false;
};
static DispatchWatch g_dispWatch[1280];
static uint32_t g_dispSkipSig[1280][3]{}; // 诊断去重：记录因“未绑定播放”被跳过的调度通道签名
static uint32_t g_dbgWaveHdr[80][3]{};
static int g_dbgWaveCount = 0;
// 已知不是调度库的通道缓存（bank,index 没变就只读 2 字节 pair，省掉后面 3 次 RPM 和头读取）
static uint16_t g_dispNonPair[1280][2]{};
static bool g_dispNonDispatch[1280]{};

// 每 tick 轻量扫描活跃通道：调度/空中音频库只有在通道真正在播时才写 play 确认，
// 后台预读（lookup 了但没有活跃通道）不会触发字幕。
static void scanDispatchChannels(uintptr_t base, LONG tick) {
    const uint32_t WAVE_POOL = 0x09af29f8, ACTIVE_MASK = 0x09aeb630;
    const uint32_t BANK_POOL = 0x0a9246e8, BANK_STRIDE = 0x868;
    struct WavePool { uintptr_t objects; uint32_t capacity, stride; } pool{};
    uintptr_t banks = 0;
    if (!readMemRaw(base + WAVE_POOL, &pool, sizeof pool) || !pool.objects || !pool.capacity ||
        pool.capacity > 1280 || pool.stride < 0xc0 || pool.stride > 0x10000) return;
    if (!readMemRaw(base + BANK_POOL, &banks, sizeof banks) || !banks) return;
    const unsigned chunks = (pool.capacity + 31) / 32;
    uint32_t mask[40]{};
    if (chunks > 40 || !readMemRaw(base + ACTIVE_MASK, mask, chunks * sizeof(uint32_t))) return;
    for (unsigned ch = 0; ch < pool.capacity; ++ch) {
        if (!(mask[ch / 32] & (1u << (ch % 32)))) { g_dispWatch[ch].active = false; continue; }
        uint16_t pair[2]{};
        if (!readMemRaw(pool.objects + (uintptr_t)ch * pool.stride + 0x68, pair, sizeof pair) || pair[0] > 0x7fff) {
            g_dispWatch[ch].active = false; continue;
        }
        if (g_dispNonDispatch[ch] && g_dispNonPair[ch][0] == pair[0] && g_dispNonPair[ch][1] == pair[1]) {
            g_dispWatch[ch].active = false; continue;
        }
        uintptr_t resource = 0, directory = 0;
        if (!readMemRaw(banks + (uintptr_t)pair[0] * BANK_STRIDE + 8, &resource, sizeof resource) || !resource ||
            !readMemRaw(resource + 0x30, &directory, sizeof directory) || !directory) {
            g_dispWatch[ch].active = false; continue;
        }
        uint32_t bh[10]{};
        if (!readMemRaw(directory, bh, 6 * sizeof(uint32_t)) || bh[0] != 0x54414441) {
            g_dispWatch[ch].active = false; continue;
        }
        uint32_t bkey[7]{};
        if (readBankKey((const void*)directory, bkey)) {
            bh[6] = bkey[3]; bh[7] = bkey[4]; bh[8] = bkey[5]; bh[9] = bkey[6];
        }
        if (!isDispatchBankSig(bh[2], bh[3], bh[4])) {
            // 诊断：确认语音/普通音频是否也走这套通道池；每个签名只记一次，最多 80 条
            if (bh[1] != 0xff250001 && g_dbgWaveCount < 80) {
                bool seen = false;
                for (int i = 0; i < g_dbgWaveCount; ++i)
                    if (g_dbgWaveHdr[i][0] == bh[2] && g_dbgWaveHdr[i][1] == bh[3] && g_dbgWaveHdr[i][2] == bh[4]) { seen = true; break; }
                if (!seen) {
                    uint32_t pos = 0, rate = 0, chn = 0;
                    bool playing = channelCursorPlaying(base, ch, &pos, &rate, &chn);
                    g_dbgWaveHdr[g_dbgWaveCount][0] = bh[2];
                    g_dbgWaveHdr[g_dbgWaveCount][1] = bh[3];
                    g_dbgWaveHdr[g_dbgWaveCount][2] = bh[4];
                    ++g_dbgWaveCount;
                    logLine("WAVEABLE ch=%u bank=%u idx=%u playing=%d hdr=%08x,%08x,%08x,%08x,%08x,%08x pos=%u rate=%u chn=%u tick=%ld",
                            ch, pair[0], pair[1], playing ? 1 : 0, bh[0], bh[1], bh[2], bh[3], bh[4], bh[5],
                            pos, rate, chn, tick);
                }
            }
            g_dispNonDispatch[ch] = true;
            g_dispNonPair[ch][0] = pair[0];
            g_dispNonPair[ch][1] = pair[1];
            g_dispWatch[ch].active = false; continue;
        }
        g_dispNonDispatch[ch] = false;
        uint32_t pos = 0, rate = 0, chn = 0;
        if (!channelCursorPlaying(base, ch, &pos, &rate, &chn)) { g_dispWatch[ch].active = false; continue; }
        const uintptr_t chObj = pool.objects + (uintptr_t)ch * pool.stride;
        uint32_t objState = 0;
        if (!channelVoiceBound(chObj, &objState)) {
            // 后台预读/解码中的通道：active 和游标都正常，但未绑定语音播放对象，不会出声
            if (g_dispSkipSig[ch][0] != bh[2] || g_dispSkipSig[ch][1] != bh[3] || g_dispSkipSig[ch][2] != bh[4]) {
                g_dispSkipSig[ch][0] = bh[2]; g_dispSkipSig[ch][1] = bh[3]; g_dispSkipSig[ch][2] = bh[4];
                uint64_t link = 0, owner = 0;
                readMemRaw(chObj + 0x08, &link, sizeof link);
                readMemRaw(chObj + 0x60, &owner, sizeof owner);
                logLine("DISPSKIP ch=%u bank=%u idx=%u pos=%u state=%08x link=%04x owner=%llx tick=%ld",
                        ch, pair[0], pair[1], pos, objState, (unsigned)(link & 0xffff),
                        (unsigned long long)owner, tick);
            }
            g_dispWatch[ch].active = false; continue;
        }
        DispatchWatch& w = g_dispWatch[ch];
        bool isNew = !w.active || w.bank != pair[0] || w.idx != pair[1] ||
                     w.h2 != bh[2] || w.h3 != bh[3] || w.h4 != bh[4] ||
                     w.kmid != bh[6] || w.klast != bh[7] || w.ke1 != bh[8] || w.ke2 != bh[9] ||
                     pos < w.lastPos;
        if (isNew) {
            w = DispatchWatch{bh[2], bh[3], bh[4], bh[6], bh[7], bh[8], bh[9], pos, pair[0], pair[1], true, false};
        } else if (!w.confirmed) {
            // 只有游标在“已绑定”状态下继续前进才算真的在出声。
            // 后台预读/解码通道常见 0x100 -> 0x10100 后游标冻结在预读位置，不会出声。
            if (pos > w.lastPos) {
                w.lastPos = pos;
                w.confirmed = true;
                PendingDispatch p{};
                if (takePendingDispatch(bh, tick, &p)) {
                    appendDispatchPlayLog(bh, p, ch, pair[0], pair[1], pos, rate, chn, tick, tick - p.tick, objState);
                } else {
                    logLine("DISPWAVE ch=%u bank=%u idx=%u hdr=%08x,%08x,%08x,%08x,%08x,%08x pos=%u rate=%u chn=%u tick=%ld",
                            ch, pair[0], pair[1], bh[0], bh[1], bh[2], bh[3], bh[4], bh[5], pos, rate, chn, tick);
                }
            }
        } else {
            w.lastPos = pos;
        }
    }
}

// 轻量扫描：只用 ReadProcessMemory（不再对每个候选地址做 VirtualQuery），
// 并且只处理 active mask 里点亮的通道。活动电台流写入 state.playing，供 Python 判断
// “当前实际在播的是广告/节目，还是 state.track 指向的下一首歌”。
static void scanRadioChannels(uintptr_t base, uint64_t tick, int* activeOut = nullptr) {
    // 与 ViceSub audio_monitor 相同的内存布局
    const uint32_t WAVE_POOL = 0x09af29f8, ACTIVE_MASK = 0x09aeb630, CURSORS = ACTIVE_MASK + 0x23a8;
    const uint32_t BANK_POOL = 0x0a9246e8, BANK_STRIDE = 0x868;
    struct WavePool { uintptr_t objects; uint32_t capacity, stride; } pool{};
    uintptr_t banks = 0;
    if (!readMemRaw(base + WAVE_POOL, &pool, sizeof pool) || !pool.objects || !pool.capacity ||
        pool.capacity > 1280 || pool.stride < 0xc0 || pool.stride > 0x10000) return;
    if (!readMemRaw(base + BANK_POOL, &banks, sizeof banks) || !banks) return;
    const unsigned chunks = (pool.capacity + 31) / 32;
    uint32_t mask[40]{};
    if (chunks > 40 || !readMemRaw(base + ACTIVE_MASK, mask, chunks * sizeof(uint32_t))) return;
    int activeCount = 0;
    for (unsigned ch = 0; ch < pool.capacity; ++ch) {
        if (!(mask[ch / 32] & (1u << (ch % 32)))) continue;
        ++activeCount;
    }
    if (activeOut) *activeOut = activeCount;
    for (unsigned ch = 0; ch < pool.capacity; ++ch) {
        RadioWatch& w = g_radioWatch[ch];
        if (!(mask[ch / 32] & (1u << (ch % 32)))) { w.active = false; continue; }
        uint16_t pair[2]{};
        if (!readMemRaw(pool.objects + (uintptr_t)ch * pool.stride + 0x68, pair, sizeof pair) || pair[0] > 0x7fff) {
            w.active = false; continue;
        }
        uintptr_t resource = 0, directory = 0;
        if (!readMemRaw(banks + (uintptr_t)pair[0] * BANK_STRIDE + 8, &resource, sizeof resource) || !resource ||
            !readMemRaw(resource + 0x30, &directory, sizeof directory) || !directory) {
            w.active = false; continue;
        }
        uint32_t header[14]{};
        if (!readMemRaw(directory, header, sizeof header) || header[0] != 0x54414441) { w.active = false; continue; }
        if (!(header[1] == 0xff250001 && header[2] == 2) ||
            !(header[3] == 64 || header[3] == 72) || (header[11] >> 24) != 0x48 || (header[13] >> 24) != 0x55) {
            // 诊断：电台主持人短句/短广告可能走另一种通道头，先记录非标准活动通道的全部头字段
            static uint32_t s_otherSig[1280][4]{};
            static LONG s_otherLogs = 0;
            uint32_t sigKey = header[1] ^ header[2] ^ header[3] ^ header[9];
            if (s_otherSig[ch][0] != pair[0] || s_otherSig[ch][1] != pair[1] || s_otherSig[ch][2] != sigKey) {
                s_otherSig[ch][0] = pair[0]; s_otherSig[ch][1] = pair[1]; s_otherSig[ch][2] = sigKey;
                if (InterlockedIncrement(&s_otherLogs) <= 60000) {
                    uint32_t pos = 0, rate = 0, chn = 0;
                    channelCursorPlaying(base, ch, &pos, &rate, &chn);
                    uint32_t objState = 0;
                    bool bound = channelVoiceBound(pool.objects + (uintptr_t)ch * pool.stride, &objState);
                    logLine("RADIOHDR ch=%u bank=%u idx=%u h=%08x,%08x,%08x,%08x,%08x,%08x,%08x,%08x,%08x,%08x,%08x,%08x,%08x pos=%u rate=%u chn=%u bound=%d state=%08x tick=%llu",
                            ch, pair[0], pair[1], header[1], header[2], header[3], header[4], header[5], header[6], header[7],
                            header[8], header[9], header[10], header[11], header[12], header[13],
                            pos, rate, chn, bound ? 1 : 0, objState, (unsigned long long)tick);
                }
            }
            if (!(w.active && w.bank == pair[0] && w.index == pair[1])) w.active = false;
            continue;
        }
        uint32_t stream = header[9] & 0x1fffffff;
        uint32_t signature = header[5] ^ header[7] ^ header[12] ^ header[13];
        uint32_t objState = 0;
        bool bound = channelVoiceBound(pool.objects + (uintptr_t)ch * pool.stride, &objState);
        struct { uint32_t reserved, samples, levels, format; } cursor{};
        if (!readMemRaw(base + CURSORS + (uintptr_t)ch * 16, &cursor, sizeof cursor)) { w.active = false; continue; }
        if (cursor.samples == 0xFFFFFFFF || !(cursor.format & (1u << 19))) { w.active = false; continue; }
        unsigned rate = cursor.format & 0xffff, channels = (cursor.format >> 16) & 3;
        if (!cursor.samples || !channels || rate < 8000) { w.active = false; continue; }
        uint32_t pos = (uint32_t)((uint64_t)cursor.samples * 1000 / (rate * channels));
        bool isNew = !w.active || w.bank != pair[0] || w.index != pair[1] || w.stream != stream || w.signature != signature || pos < w.lastPos;
        if (isNew) {
            w = RadioWatch{};
            w.active = true; w.bank = pair[0]; w.index = pair[1]; w.stream = stream; w.signature = signature;
            static LONG s_playLogs = 0;
            if (InterlockedIncrement(&s_playLogs) <= 600)
                logLine("RADIOPLAY ch=%u bank=%u idx=%u stream=%08x sig=%08x pos=%u rate=%u chn=%u station=%08x bound=%d tick=%llu",
                        ch, pair[0], pair[1], stream, signature, pos, rate, channels,
                        (uint32_t)g_liveStation, bound ? 1 : 0, (unsigned long long)tick);
        }
        w.bound = bound;
        w.lastPos = pos;
        w.lastTick = tick;
    }
}
static uint64_t callNative0(uint64_t hash) {
    nativeInit(hash);
    uint64_t* r = nativeCall();
    return r ? r[0] : 0;
}
static uint64_t callNative1(uint64_t hash, uint64_t arg) {
    nativeInit(hash);
    nativePush64(arg);
    uint64_t* r = nativeCall();
    return r ? r[0] : 0;
}

// ---- 只读警情 native 状态：先只写 AudioProbe.state 和日志，不参与过滤/卡片 ----
struct LawNativeState {
    int wanted;
    int score;
    float seen;
    int found;
    int incident;
    int arrested;
    uint32_t dispatch;
    int witnesses;
    uint32_t ok;
};
static LawNativeState g_lawNative{};
static const uint32_t LAW_OK_WANTED = 1u;
static const uint32_t LAW_OK_SCORE = 2u;
static const uint32_t LAW_OK_SEEN = 4u;
static const uint32_t LAW_OK_FOUND = 8u;
static const uint32_t LAW_OK_INCIDENT = 16u;
static const uint32_t LAW_OK_ARRESTED = 32u;
static const uint32_t LAW_OK_DISPATCH = 64u;
static const uint32_t LAW_OK_WITNESSES = 128u;

static uint64_t* callLawNative(uint64_t hash, uint64_t a0, uint64_t a1,
                               uint64_t a2, uint64_t a3, int count) {
    nativeInit(hash);
    uint64_t args[4] = { a0, a1, a2, a3 };
    for (int i = 0; i < count; ++i) nativePush64(args[i]);
    return nativeCall();
}

static bool lawStateEqual(const LawNativeState& a, const LawNativeState& b) {
    bool seenSame = (a.seen != a.seen && b.seen != b.seen) || a.seen == b.seen;
    return a.wanted == b.wanted && a.score == b.score &&
           seenSame &&
           a.found == b.found && a.incident == b.incident &&
           a.arrested == b.arrested && a.dispatch == b.dispatch &&
           a.witnesses == b.witnesses && a.ok == b.ok;
}

static void pollLawNative(uint64_t pedLo, uint64_t pedHi, uint64_t tick) {
    LawNativeState n{};
    if (pedLo || pedHi) {
        uint64_t* r = nullptr;
        // 参数签名按 ViceHook 0.9.0 静态 native 表：e 为实体（pedLo,pedHi 两槽）。
        r = callLawNative(0xF6740262543ACD06ULL, pedLo, pedHi, 0, 0, 2);
        if (r) { n.wanted = (int)(int32_t)(uint32_t)r[0]; n.ok |= LAW_OK_WANTED; }
        r = callLawNative(0xB7E09B7422A029FEULL, pedLo, pedHi, 0, 0, 2);
        if (r) { n.score = (int)(int32_t)(uint32_t)r[0]; n.ok |= LAW_OK_SCORE; }
        r = callLawNative(0xE206F7AA8E825DD7ULL, pedLo, pedHi, 0, 1, 4);
        if (r) { memcpy(&n.seen, &r[0], 4); n.ok |= LAW_OK_SEEN; }
        r = callLawNative(0xAD75FD1766BA5C1DULL, pedLo, pedHi, 0, 1, 4);
        if (r) { n.found = r[0] ? 1 : 0; n.ok |= LAW_OK_FOUND; }
        r = callLawNative(0xEA75345552BFE39CULL, pedLo, pedHi, 0, 1, 4);
        if (r) { n.incident = r[0] ? 1 : 0; n.ok |= LAW_OK_INCIDENT; }
        r = callLawNative(0xBA0129776F5F60C5ULL, pedLo, pedHi, 0, 0, 2);
        if (r) { n.arrested = (int)(int32_t)(uint32_t)r[0]; n.ok |= LAW_OK_ARRESTED; }
        r = callLawNative(0xEBE3619BEB718537ULL, pedLo, pedHi, 0, 1, 4);
        if (r) { n.dispatch = (uint32_t)r[0]; n.ok |= LAW_OK_DISPATCH; }
        r = callLawNative(0xD7790B74961E7E88ULL, pedLo, pedHi, 0, 0, 2);
        if (r) { n.witnesses = r[0] ? 1 : 0; n.ok |= LAW_OK_WITNESSES; }
    }
    g_lawNative = n;
    static LawNativeState last{};
    static bool logged = false;
    static uint64_t lastLogTick = 0;
    if (!logged || !lawStateEqual(n, last) || tick - lastLogTick >= 40) {
        float seenOut = ((n.ok & LAW_OK_SEEN) && n.seen == n.seen && fabsf(n.seen) < 1e9f) ? n.seen : -1.0f;
        logLine("LAWNATIVE tick=%llu ok=%u wanted=%d score=%d seen=%.2f found=%d incident=%d arrested=%d dispatch=%08x witnesses=%d",
                (unsigned long long)tick, n.ok, n.wanted, n.score, seenOut, n.found, n.incident,
                n.arrested, n.dispatch, n.witnesses);
        last = n;
        logged = true;
        lastLogTick = tick;
    }
}

static wchar_t g_statePath[MAX_PATH];
static wchar_t g_stateTmp[MAX_PATH];
static void initStatePaths() {
    wchar_t path[MAX_PATH]{};
    DWORD n = GetModuleFileNameW(g_module, path, MAX_PATH);
    if (!n || n >= MAX_PATH) return;
    wchar_t* slash = wcsrchr(path, L'\\');
    if (!slash) return;
    wcscpy_s(slash + 1, MAX_PATH - (slash + 1 - path), L"AudioProbe.state");
    wcscpy_s(g_statePath, path);
    wcscpy_s(slash + 1, MAX_PATH - (slash + 1 - path), L"AudioProbe.state.tmp");
    wcscpy_s(g_stateTmp, path);
}
static void writeState(uint32_t ns, uint32_t track, float clock, float length,
                       uint32_t station, uint32_t tuned, uint32_t on,
                       uint32_t started, uint32_t retune, uint64_t tick) {
    if (!g_statePath[0]) initStatePaths();
    if (!g_statePath[0]) return;
    StemEvent snap[32]{};
    LONG sc = 0;
    EnterCriticalSection(&g_logLock);
    sc = g_stemCount < 32 ? g_stemCount : 32;
    for (LONG i = 0; i < sc; ++i) snap[i] = g_stems[i];
    LeaveCriticalSection(&g_logLock);
    float px = 0, py = 0, pz = 0;
    bool posOk = getPlayerPos(&px, &py, &pz);
    float cyaw = 0, cpitch = 0, cfx = 0, cfy = 0;
    bool camOk = getCamRot(&cyaw, &cpitch, &cfx, &cfy);
    FILE* f = nullptr;
    if (_wfopen_s(&f, g_stateTmp, L"wb") == 0 && f) {
        fprintf(f, "{\"ns\":%u,\"track\":%u,\"clock\":%.3f,\"length\":%.3f,"
                   "\"station\":%u,\"tuned\":%u,\"on\":%u,"
                   "\"started\":%u,\"retune\":%u,\"tick\":%llu,"
                   "\"posok\":%d,\"px\":%.2f,\"py\":%.2f,\"pz\":%.2f,"
                   "\"camok\":%d,\"yaw\":%.3f,\"pitch\":%.3f,\"fx\":%.5f,\"fy\":%.5f,\"stems\":[",
                ns, track, clock, length, station, tuned, on, started, retune,
                (unsigned long long)tick, posOk ? 1 : 0, px, py, pz,
                camOk ? 1 : 0, cyaw, cpitch, cfx, cfy);
        for (LONG i = 0; i < sc; ++i) {
            if (i) fputc(',', f);
            fprintf(f, "{\"t\":%ld,\"s\":%u,\"g\":%u}", (long)snap[i].tick,
                    snap[i].stream, snap[i].sig);
        }
        fputs("],\"playing\":[", f);
        bool firstPlay = true;
        for (unsigned ch = 0; ch < 1280; ++ch) {
            const RadioWatch& w = g_radioWatch[ch];
            if (!w.active || w.lastTick + 2 < tick) continue;
            if (!firstPlay) fputc(',', f);
            fprintf(f, "{\"c\":%u,\"s\":%u,\"g\":%u,\"p\":%u,\"b\":%d,\"t\":%llu}",
                    ch, w.stream, w.signature, w.lastPos, w.bound ? 1 : 0, (unsigned long long)w.lastTick);
            firstPlay = false;
        }
        fputs("],\"native\":{", f);
        float seenOut = ((g_lawNative.ok & LAW_OK_SEEN) && g_lawNative.seen == g_lawNative.seen &&
                         fabsf(g_lawNative.seen) < 1e9f) ? g_lawNative.seen : -1.0f;
        fprintf(f, "\"ok\":%u,\"wanted\":%d,\"score\":%d,\"seen\":%.2f,\"found\":%d,"
                   "\"incident\":%d,\"arrested\":%d,\"dispatch\":%u,\"witnesses\":%d",
                g_lawNative.ok, g_lawNative.wanted, g_lawNative.score, seenOut,
                g_lawNative.found, g_lawNative.incident, g_lawNative.arrested,
                g_lawNative.dispatch, g_lawNative.witnesses);
        fputs("}}\n", f);
        fclose(f);
        MoveFileExW(g_stateTmp, g_statePath, MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH);
    }
}

// ---- XAudio2 final-gain diagnostic (opt-in: AudioProbe.xaudio.enable) ----
// 只记录 IXAudio2Voice 标准音量/矩阵/滤波调用，不修改参数、不拦截返回值。
// 注意：IXAudio2Voice 宏方法从 vtable slot 3 开始；SetFilterParameters/SetVolume/
// SetChannelVolumes/SetOutputMatrix 的真实 slot 是 11/15/17/19，不是宏内序号 8/12/14/16。
namespace xgain {

typedef HRESULT (WINAPI *SetFilterFn)(void* voice, const XAUDIO2_FILTER_PARAMETERS* params, UINT32 op);
typedef HRESULT (WINAPI *SetVolumeFn)(void* voice, float volume, UINT32 op);
typedef HRESULT (WINAPI *SetChannelVolumesFn)(void* voice, UINT32 channels, const float* volumes, UINT32 op);
typedef HRESULT (WINAPI *SetOutputMatrixFn)(void* voice, void* destination,
                                           UINT32 sourceChannels, UINT32 destinationChannels,
                                           const float* matrix, UINT32 op);
typedef HRESULT (WINAPI *XAudio2CreateFn)(IXAudio2** engine, UINT32 flags, XAUDIO2_PROCESSOR processor);

struct VTableEntry {
    void** vt;
    char kind[16];
    void* orig[4]; // filter, volume, channel volumes, output matrix
};

static CRITICAL_SECTION g_lock;
static bool g_lockReady = false;
static VTableEntry g_entries[8];
static int g_entryCount = 0;
static volatile LONG g_seq = 0;

static bool markerEnabled() {
    wchar_t path[MAX_PATH]{};
    DWORD n = GetModuleFileNameW(g_module, path, MAX_PATH);
    if (!n || n >= MAX_PATH) return false;
    wchar_t* slash = wcsrchr(path, L'\\');
    if (!slash) return false;
    wcscpy_s(slash + 1, MAX_PATH - (slash + 1 - path), L"AudioProbe.xaudio.enable");
    DWORD attr = GetFileAttributesW(path);
    return attr != INVALID_FILE_ATTRIBUTES && !(attr & FILE_ATTRIBUTE_DIRECTORY);
}

static void jsonPath(wchar_t* path, size_t cch) {
    path[0] = 0;
    DWORD n = GetModuleFileNameW(g_module, path, (DWORD)cch);
    if (!n || n >= cch) return;
    wchar_t* slash = wcsrchr(path, L'\\');
    if (!slash) { path[0] = 0; return; }
    wcscpy_s(slash + 1, cch - (slash + 1 - path), L"AudioProbe.xaudio.jsonl");
}

static bool findInfo(void* voice, int method, void** original, char* kind, size_t kindCch) {
    if (original) *original = nullptr;
    if (kind && kindCch) kind[0] = 0;
    if (!voice || !g_lockReady || method < 0 || method >= 4) return false;

    void** vt = nullptr;
    if (!safeReadRaw(voice, &vt, sizeof(vt)) || !vt) return false;

    bool found = false;
    EnterCriticalSection(&g_lock);
    for (int i = 0; i < g_entryCount; ++i) {
        if (g_entries[i].vt == vt) {
            if (original) *original = g_entries[i].orig[method];
            if (kind && kindCch) {
                strncpy_s(kind, kindCch, g_entries[i].kind, _TRUNCATE);
            }
            found = true;
            break;
        }
    }
    LeaveCriticalSection(&g_lock);
    return found;
}

static void writeWallTime(FILE* f) {
    FILETIME ft{};
    GetSystemTimeAsFileTime(&ft);
    ULARGE_INTEGER li{};
    li.LowPart = ft.dwLowDateTime;
    li.HighPart = ft.dwHighDateTime;
    const unsigned long long epoch1601To1970 = 116444736000000000ULL;
    if (li.QuadPart > epoch1601To1970) {
        unsigned long long unixMs = (li.QuadPart - epoch1601To1970) / 10000ULL;
        fprintf(f, ",\"wt\":%llu", unixMs);
    }
}

static void writePosition(FILE* f) {
    float px = 0, py = 0, pz = 0;
    if (getPlayerPos(&px, &py, &pz) &&
        px == px && py == py && pz == pz &&
        fabsf(px) < 20000.f && fabsf(py) < 20000.f && fabsf(pz) < 3000.f) {
        fprintf(f, ",\"x\":%.3f,\"y\":%.3f,\"z\":%.3f", px, py, pz);
    }
}

static HRESULT WINAPI filterDetour(void* voice, const XAUDIO2_FILTER_PARAMETERS* params, UINT32 op) {
    SetFilterFn original = nullptr;
    char kind[16]{};
    findInfo(voice, 0, (void**)&original, kind, sizeof kind);
    HRESULT hr = original ? original(voice, params, op) : E_NOINTERFACE;

    XAUDIO2_FILTER_PARAMETERS p{};
    bool has = params && safeReadRaw(params, &p, sizeof p);
    LONG seq = InterlockedIncrement(&g_seq);

    wchar_t path[MAX_PATH]{};
    jsonPath(path, MAX_PATH);
    if (path[0]) {
        FILE* f = nullptr;
        if (_wfopen_s(&f, path, L"ab") == 0 && f) {
            fprintf(f,
                    "{\"t\":%llu,\"seq\":%ld,\"m\":\"filter\",\"voice\":\"0x%llx\",\"kind\":\"%s\","
                    "\"hr\":%ld,\"op\":%u",
                    (unsigned long long)GetTickCount64(), seq,
                    (unsigned long long)voice, kind, (long)hr, op);
            if (has) {
                fprintf(f, ",\"type\":%d,\"freq\":%.6g,\"oneOverQ\":%.6g",
                        (int)p.Type, p.Frequency, p.OneOverQ);
            }
            writeWallTime(f);
            writePosition(f);
            fputs("}\n", f);
            fclose(f);
        }
    }
    return hr;
}

static HRESULT WINAPI volumeDetour(void* voice, float volume, UINT32 op) {
    SetVolumeFn original = nullptr;
    char kind[16]{};
    findInfo(voice, 1, (void**)&original, kind, sizeof kind);
    HRESULT hr = original ? original(voice, volume, op) : E_NOINTERFACE;

    LONG seq = InterlockedIncrement(&g_seq);
    wchar_t path[MAX_PATH]{};
    jsonPath(path, MAX_PATH);
    if (path[0]) {
        FILE* f = nullptr;
        if (_wfopen_s(&f, path, L"ab") == 0 && f) {
            fprintf(f,
                    "{\"t\":%llu,\"seq\":%ld,\"m\":\"volume\",\"voice\":\"0x%llx\",\"kind\":\"%s\","
                    "\"hr\":%ld,\"op\":%u,\"v\":%.8g",
                    (unsigned long long)GetTickCount64(), seq,
                    (unsigned long long)voice, kind, (long)hr, op, volume);
            writeWallTime(f);
            writePosition(f);
            fputs("}\n", f);
            fclose(f);
        }
    }
    return hr;
}

static HRESULT WINAPI channelVolumesDetour(void* voice, UINT32 channels,
                                           const float* volumes, UINT32 op) {
    SetChannelVolumesFn original = nullptr;
    char kind[16]{};
    findInfo(voice, 2, (void**)&original, kind, sizeof kind);
    HRESULT hr = original ? original(voice, channels, volumes, op) : E_NOINTERFACE;

    float vals[64]{};
    float maxV = 0.f, sumAbs = 0.f;
    bool has = channels > 0 && channels <= 64 && volumes &&
               readable((uintptr_t)volumes, (size_t)channels * sizeof(float));
    if (has) {
        has = safeReadRaw(volumes, vals, (size_t)channels * sizeof(float));
        if (has) {
            for (UINT32 i = 0; i < channels; ++i) {
                float a = fabsf(vals[i]);
                if (a > maxV) maxV = a;
                sumAbs += a;
            }
        }
    }

    LONG seq = InterlockedIncrement(&g_seq);
    wchar_t path[MAX_PATH]{};
    jsonPath(path, MAX_PATH);
    if (path[0]) {
        FILE* f = nullptr;
        if (_wfopen_s(&f, path, L"ab") == 0 && f) {
            fprintf(f,
                    "{\"t\":%llu,\"seq\":%ld,\"m\":\"channel\",\"voice\":\"0x%llx\",\"kind\":\"%s\","
                    "\"hr\":%ld,\"op\":%u,\"n\":%u,\"max\":%.8g,\"sumAbs\":%.8g",
                    (unsigned long long)GetTickCount64(), seq,
                    (unsigned long long)voice, kind, (long)hr, op,
                    channels, maxV, sumAbs);
            if (has) {
                fputs(",\"v\":[", f);
                UINT32 show = channels < 16 ? channels : 16;
                for (UINT32 i = 0; i < show; ++i) {
                    if (i) fputc(',', f);
                    fprintf(f, "%.6g", vals[i]);
                }
                fputc(']', f);
            }
            writeWallTime(f);
            writePosition(f);
            fputs("}\n", f);
            fclose(f);
        }
    }
    return hr;
}

static HRESULT WINAPI outputMatrixDetour(void* voice, void* destination,
                                         UINT32 sourceChannels, UINT32 destinationChannels,
                                         const float* matrix, UINT32 op) {
    SetOutputMatrixFn original = nullptr;
    char kind[16]{};
    findInfo(voice, 3, (void**)&original, kind, sizeof kind);
    HRESULT hr = original ? original(voice, destination, sourceChannels,
                                     destinationChannels, matrix, op) : E_NOINTERFACE;

    const UINT32 total = sourceChannels * destinationChannels;
    float vals[64]{};
    float maxV = 0.f, sumAbs = 0.f;
    bool has = sourceChannels > 0 && destinationChannels > 0 &&
               total <= 64 && matrix &&
               readable((uintptr_t)matrix, (size_t)total * sizeof(float));
    if (has) {
        has = safeReadRaw(matrix, vals, (size_t)total * sizeof(float));
        if (has) {
            for (UINT32 i = 0; i < total; ++i) {
                float a = fabsf(vals[i]);
                if (a > maxV) maxV = a;
                sumAbs += a;
            }
        }
    }

    LONG seq = InterlockedIncrement(&g_seq);
    wchar_t path[MAX_PATH]{};
    jsonPath(path, MAX_PATH);
    if (path[0]) {
        FILE* f = nullptr;
        if (_wfopen_s(&f, path, L"ab") == 0 && f) {
            fprintf(f,
                    "{\"t\":%llu,\"seq\":%ld,\"m\":\"matrix\",\"voice\":\"0x%llx\",\"kind\":\"%s\","
                    "\"hr\":%ld,\"op\":%u,\"dst\":\"0x%llx\",\"srcN\":%u,\"dstN\":%u,"
                    "\"n\":%u,\"max\":%.8g,\"sumAbs\":%.8g",
                    (unsigned long long)GetTickCount64(), seq,
                    (unsigned long long)voice, kind, (long)hr, op,
                    (unsigned long long)destination,
                    sourceChannels, destinationChannels, total, maxV, sumAbs);
            if (has) {
                fputs(",\"v\":[", f);
                UINT32 show = total < 16 ? total : 16;
                for (UINT32 i = 0; i < show; ++i) {
                    if (i) fputc(',', f);
                    fprintf(f, "%.6g", vals[i]);
                }
                fputc(']', f);
            }
            writeWallTime(f);
            writePosition(f);
            fputs("}\n", f);
            fclose(f);
        }
    }
    return hr;
}

static bool patchVoice(void* voice, const char* kind) {
    if (!voice || !g_lockReady) return false;

    void** vt = nullptr;
    if (!safeReadRaw(voice, &vt, sizeof(vt)) || !vt ||
        !readable((uintptr_t)vt, 20 * sizeof(void*))) {
        return false;
    }

    static const int slots[4] = {11, 15, 17, 19};
    void* detours[4] = {
        (void*)&filterDetour,
        (void*)&volumeDetour,
        (void*)&channelVolumesDetour,
        (void*)&outputMatrixDetour,
    };

    EnterCriticalSection(&g_lock);
    for (int i = 0; i < g_entryCount; ++i) {
        if (g_entries[i].vt == vt) {
            LeaveCriticalSection(&g_lock);
            return true;
        }
    }
    if (g_entryCount >= _countof(g_entries)) {
        LeaveCriticalSection(&g_lock);
        return false;
    }

    VTableEntry& entry = g_entries[g_entryCount];
    entry.vt = vt;
    strncpy_s(entry.kind, kind ? kind : "unknown", _TRUNCATE);
    for (int i = 0; i < 4; ++i) entry.orig[i] = vt[slots[i]];
    ++g_entryCount;

    bool ok = true;
    for (int i = 0; i < 4; ++i) {
        DWORD oldProtect = 0;
        if (!VirtualProtect(&vt[slots[i]], sizeof(void*), PAGE_READWRITE, &oldProtect)) {
            ok = false;
            continue;
        }
        vt[slots[i]] = detours[i];
        DWORD ignored = 0;
        VirtualProtect(&vt[slots[i]], sizeof(void*), oldProtect, &ignored);
    }
    LeaveCriticalSection(&g_lock);

    logLine("xaudio patch kind=%s vt=%p ok=%d", kind, (void*)vt, (int)ok);
    return ok;
}

static DWORD WINAPI diagnosticThread(LPVOID) {
    if (!markerEnabled()) {
        logLine("xaudio diagnostic disabled: create AudioProbe.xaudio.enable to opt in");
        return 0;
    }

    InitializeCriticalSection(&g_lock);
    g_lockReady = true;
    logLine("xaudio diagnostic enabled");

    HMODULE xa = nullptr;
    for (int i = 0; i < 120 && !xa; ++i) {
        xa = GetModuleHandleW(L"xaudio2_9.dll");
        if (!xa) Sleep(1000);
    }
    if (!xa) {
        logLine("xaudio diagnostic: xaudio2_9.dll not loaded, skipped");
        return 0;
    }

    auto create = (XAudio2CreateFn)GetProcAddress(xa, "XAudio2Create");
    if (!create) {
        logLine("xaudio diagnostic: XAudio2Create export missing");
        return 0;
    }

    // 创建不启动、不提交音频的最小音频图，用它拿到系统 XAudio2 具体类的共享 vtable。
    // 某些 XAudio2 版本要求先有 mastering voice，否则 CreateSource/Submix 返回 INVALID_CALL。
    // 游戏音频初始化可能晚于 ASI DllMain，因此在十分钟内重试。
    HRESULT coHr = CoInitializeEx(nullptr, 0);
    (void)coHr;

    WAVEFORMATEX fmt{};
    fmt.wFormatTag = WAVE_FORMAT_IEEE_FLOAT;
    fmt.nChannels = 1;
    fmt.nSamplesPerSec = 48000;
    fmt.nAvgBytesPerSec = 48000 * sizeof(float);
    fmt.nBlockAlign = sizeof(float);
    fmt.wBitsPerSample = 32;
    fmt.cbSize = 0;

    ULONGLONG deadline = GetTickCount64() + 10ULL * 60ULL * 1000ULL;
    int attempt = 0;
    while (GetTickCount64() < deadline) {
        ++attempt;
        IXAudio2* engine = nullptr;
        HRESULT hr = create(&engine, 0, (XAUDIO2_PROCESSOR)1);
        if (FAILED(hr) || !engine) {
            if (attempt <= 5 || attempt % 15 == 0)
                logLine("xaudio diagnostic: XAudio2Create failed attempt=%d hr=0x%08lx",
                        attempt, (unsigned long)hr);
            Sleep(2000);
            continue;
        }

        IXAudio2MasteringVoice* master = nullptr;
        HRESULT hrMaster = engine->CreateMasteringVoice(&master);
        IXAudio2SourceVoice* source = nullptr;
        HRESULT hrSource = engine->CreateSourceVoice(&source, &fmt, 0, XAUDIO2_DEFAULT_FREQ_RATIO,
                                                     nullptr, nullptr, nullptr);
        IXAudio2SubmixVoice* submix = nullptr;
        HRESULT hrSubmix = engine->CreateSubmixVoice(&submix, 1, 48000, 0, 0, nullptr, nullptr);

        bool patched = false;
        if (SUCCEEDED(hrMaster) && master) patched |= patchVoice(master, "master");
        if (SUCCEEDED(hrSource) && source) patched |= patchVoice(source, "source");
        if (SUCCEEDED(hrSubmix) && submix) patched |= patchVoice(submix, "submix");

        // 自测：这些是我们自己创建且不会 Start/提交缓冲的空 voice，不会发声。
        // 若 JSONL 中没有这两条，说明 detour/文件路径/vtable 仍有问题。
        if (master) master->SetVolume(0.875f, XAUDIO2_COMMIT_NOW);
        if (source) source->SetVolume(0.375f, XAUDIO2_COMMIT_NOW);

        if (patched) {
            logLine("xaudio diagnostic: ready attempt=%d master=0x%08lx source=0x%08lx submix=0x%08lx",
                    attempt, (unsigned long)hrMaster, (unsigned long)hrSource, (unsigned long)hrSubmix);
            // 故意泄漏 engine/voice 指针：保持 XAudio2 DLL、音频图和 vtable 生命周期。
            return 0;
        }

        if (attempt <= 5 || attempt % 15 == 0) {
            logLine("xaudio diagnostic: voice create failed attempt=%d master=0x%08lx source=0x%08lx submix=0x%08lx",
                    attempt, (unsigned long)hrMaster, (unsigned long)hrSource, (unsigned long)hrSubmix);
        }
        if (master) master->DestroyVoice();
        if (source) source->DestroyVoice();
        if (submix) submix->DestroyVoice();
        engine->Release();
        Sleep(2000);
    }

    logLine("xaudio diagnostic: timed out waiting for XAudio2 voice creation");
    return 0;
}

} // namespace xgain

static uintptr_t getGameBaseCompat() {
    if (g_viseMode) {
        if (!g_viseHost || !g_viseHost->target_image) return 0;
        vise_target_image_info_v1 info{};
        info.size = (uint32_t)sizeof(info);
        vise_status_t st = g_viseHost->target_image(g_viseHost->ctx, &info);
        if (st != VISE_OK) return 0;
        return (uintptr_t)info.base_address;
    }
    HMODULE vh = GetModuleHandleW(L"ViceHook.dll");
    auto pGetGameBase = vh ? (void* (*)())GetProcAddress(vh, "getGameBase") : nullptr;
    return pGetGameBase ? (uintptr_t)pGetGameBase() : 0;
}

static void scriptMain() {
    uintptr_t base = getGameBaseCompat();
    logLine("AudioProbe v2 start: loader=%s module=%p base=%p",
            g_viseMode ? "VISE" : "ViceHook", g_module, (void*)base);
    for (int waits = 0; !base; ++waits) {
        if (waits == 0 || waits % 10 == 0) {
            if (g_viseMode) {
                vise_target_image_info_v1 info{};
                info.size = (uint32_t)sizeof(info);
                vise_status_t st = g_viseHost && g_viseHost->target_image
                    ? g_viseHost->target_image(g_viseHost->ctx, &info) : VISE_ERR_UNAVAILABLE;
                logLine("waiting for VISE target image: status=%d (%s) base=%llx",
                        (int)st, vise_status_name(st), (unsigned long long)info.base_address);
            } else {
                logLine("waiting for ViceHook game base");
            }
        }
        scriptWaitMs(1000);
        base = getGameBaseCompat();
    }
    g_gameBase = base;
    initAimPaths();
    if (g_aimPath[0]) DeleteFileW(g_aimPath);   // 清掉上一局残留的旧镜头方向，聚焦必须只用本局新写的数据

    bool speechOk = matchBytes(base, 0x051dc3c0, g_speechExpected, sizeof g_speechExpected, "speech");
    bool lookupOk = matchBytes(base, 0x04fffb00, g_lookupExpected, sizeof g_lookupExpected, "lookup");
    const uint64_t N_SPEECH = 0x56c92433b5671dd7ULL;
    const uint64_t N_CAMROT = 0xA7D6A859FDAD2D4AULL;
    bool camNative = nativeExists(N_CAMROT) ? true : false;
    logLine("native SPEECH=%d CAMROT=%d", (int)nativeExists(N_SPEECH), (int)camNative);
    logLine("native STATION=%d TRACK=%d CLOCK=%d LENGTH=%d STARTED=%d RETUNE=%d",
            (int)nativeExists(0x0329d4db2fc4c2d5ULL), (int)nativeExists(0x82c12348be8ef532ULL),
            (int)nativeExists(0x9f04fc8ddb7dc4caULL), (int)nativeExists(0xbd161dcea2827a85ULL),
            (int)nativeExists(0x53342055dcf38688ULL), (int)nativeExists(0xb5deb19a5eae58c6ULL));

    if (speechOk) {
        bool installed = installSpeechHook(base);
        logLine("speech hook installed=%d target=%llx", (int)installed, (unsigned long long)(base + 0x051dc3c0));
    } else {
        logLine("speech pattern mismatch, hook skipped");
    }
    if (loudnessDiagEnabled()) {
        bool installed = installLoudnessHook(base);
        logLine("loudness diagnostic hook installed=%d target=%llx",
                (int)installed, (unsigned long long)(base + 0x0072D840));
    } else {
        logLine("loudness diagnostic disabled: create AudioProbe.loudness.enable to opt in");
    }
    if (lookupOk) {
        bool installed = installLookupHook(base);
        logLine("lookup hook installed=%d target=%llx", (int)installed, (unsigned long long)(base + 0x04fffb00));
    } else {
        logLine("lookup pattern mismatch, hook skipped");
    }

    uint64_t tick = 0;
    uint32_t lastStation = 0, lastTuned = 0, lastOn = 0;
    uint64_t lastVehLo = 0, lastVehHi = 0;
    LONG lastInRadio = 0;
    for (;;) {
        ++tick;
        InterlockedExchange(&g_probeTick, (LONG)tick);
        // 查玩家车辆与电台状态
        const uint64_t N_PLAYER_PED = 0x6471f11ff69d8a77ULL;
        const uint64_t N_VEH = 0xe5d157829f6b52feULL;
        const uint64_t N_STATION = 0x383462bd52ad0e50ULL;
        const uint64_t N_ON = 0x2d6c7d8a73506b74ULL;
        const uint64_t N_TUNED = 0x54a9d57abe784094ULL;
        nativeInit(N_PLAYER_PED);
        uint64_t* pr = nativeCall();
        uint64_t pedLo = pr ? pr[0] : 0, pedHi = pr ? pr[1] : 0;
        pollLawNative(pedLo, pedHi, tick);
        // 玩家坐标：原生 GET_ENTITY_COORDS(PLAYER_PED_ID, true)（SDK verified-medium）
        if (pedLo || pedHi) {
            nativeInit(0x6C660BB25792A0F9ULL);
            nativePush64(pedLo); nativePush64(pedHi); nativePush64(1);
            uint64_t* cr = nativeCall();
            if (cr) {
                float px = 0, py = 0, pz = 0;
                memcpy(&px, &cr[0], 4);
                memcpy(&py, (const uint8_t*)&cr[0] + 4, 4);
                memcpy(&pz, &cr[1], 4);
                if (px == px && py == py && pz == pz && (px != 0 || py != 0) &&
                    fabsf(px) < 20000.f && fabsf(py) < 20000.f && fabsf(pz) < 3000.f) {
                    setPlayerPos(px, py, pz);
                    static int posLogs = 0;
                    if (posLogs < 5 || (tick % 60) == 0) {
                        if (posLogs < 20)
                            logLine("PLAYERPOS tick=%llu x=%.2f y=%.2f z=%.2f", (unsigned long long)tick, px, py, pz);
                        ++posLogs;
                    }
                }
            }
        }
        uint64_t vehLo = 0, vehHi = 0;
        if (pedLo || pedHi) {
            nativeInit(N_VEH);
            nativePush64(pedLo); nativePush64(pedHi); nativePush64(0);
            uint64_t* vr = nativeCall();
            if (vr) { vehLo = vr[0]; vehHi = vr[1]; }
        }
        uint32_t station = 0, tuned = 0, on = 0;
        if (vehLo || vehHi) {
            nativeInit(N_STATION); nativePush64(vehLo); nativePush64(vehHi);
            uint64_t* r = nativeCall(); if (r) station = (uint32_t)r[0];
            nativeInit(N_ON); nativePush64(vehLo); nativePush64(vehHi); nativePush64(0);
            r = nativeCall(); if (r) on = (uint32_t)r[0];
            nativeInit(N_TUNED); nativePush64(vehLo); nativePush64(vehHi);
            r = nativeCall(); if (r) tuned = (uint32_t)r[0];
        }
        LONG inRadio = ((vehLo || vehHi) && station && station != 0xFFFFFFFF) ? 1 : 0;
        if (inRadio != lastInRadio) {
            logLine("RADIOENTER=%ld tick=%llu veh=%016llx:%016llx station=%08x tuned=%08x on=%u",
                    inRadio, (unsigned long long)tick, (unsigned long long)vehLo, (unsigned long long)vehHi,
                    station, tuned, on);
            lastInRadio = inRadio;
        }
        InterlockedExchange(&g_inRadio, inRadio);
        InterlockedExchange(&g_liveStation, (LONG)station);
        if (station != lastStation || tuned != lastTuned || on != lastOn || vehLo != lastVehLo || vehHi != lastVehHi) {
            logLine("RADIOSTATE tick=%llu veh=%016llx:%016llx station=%08x tuned=%08x on=%u",
                    (unsigned long long)tick, (unsigned long long)vehLo, (unsigned long long)vehHi,
                    station, tuned, on);
            lastStation = station; lastTuned = tuned; lastOn = on; lastVehLo = vehLo; lastVehHi = vehHi;
        }
        uint32_t ns = 0, started = 0, retune = 0, track = 0;
        float clock = -1.0f, length = -1.0f;
        // 原生电台状态不只车里：角色戴耳机步行听电台时也要查询
        ns = (uint32_t)callNative0(0x0329d4db2fc4c2d5ULL);
        started = (uint32_t)callNative1(0x53342055dcf38688ULL, 0);
        retune = (uint32_t)callNative0(0xb5deb19a5eae58c6ULL);
        if (ns && started) {
            track = (uint32_t)callNative1(0x82c12348be8ef532ULL, ns);
            uint64_t cv = callNative1(0x9f04fc8ddb7dc4caULL, ns);
            uint64_t lv = callNative1(0xbd161dcea2827a85ULL, ns);
            memcpy(&clock, &cv, 4); memcpy(&length, &lv, 4);
        }
        // 扫描每 1Hz 都做：不只是玩家自己的电台，步行时场景音响/环境广播也要把
        // 真正绑定了语音通道的流写进 state.playing，供 Python 用 stream hash 识别歌曲。
        static LONGLONG scanSumUs = 0, scanMaxUs = 0;
        static LONG scanRuns = 0, scanActiveMax = 0;
        if ((tick & 1) == 0) {
            LARGE_INTEGER freq{}, t0{}, t1{};
            QueryPerformanceFrequency(&freq);
            QueryPerformanceCounter(&t0);
            int activeCh = 0;
            scanRadioChannels(base, tick, &activeCh);
            QueryPerformanceCounter(&t1);
            LONGLONG us = (t1.QuadPart - t0.QuadPart) * 1000000 / (freq.QuadPart ? freq.QuadPart : 1);
            ++scanRuns;
            scanSumUs += us;
            if (us > scanMaxUs) scanMaxUs = us;
            if (activeCh > scanActiveMax) scanActiveMax = activeCh;
        }
        static uint32_t lns, ltrack, lstarted, lretune;
        static int lclock10 = -99999;
        int c10 = (int)(clock * 10);
        if (ns || started) {
            if (ns != lns || track != ltrack || started != lstarted || retune != lretune || c10 != lclock10 || tick % 4 == 0) {
                logLine("MEDIA tick=%llu inVeh=%ld vehStation=%08x ns=%08x tuned=%08x on=%u started=%u retune=%u track=%08x clock=%.3f length=%.3f",
                        (unsigned long long)tick, inRadio, station, ns, tuned, on, started, retune, track, clock, length);
                lns = ns; ltrack = track; lstarted = started; lretune = retune; lclock10 = c10;
            }
        }
        writeState(ns, track, clock, length, station, tuned, on, started, retune, tick);
        if (hasPendingDispatch((LONG)tick)) scanDispatchChannels(base, (LONG)tick);
        if (tick % 20 == 0)
            logLine("heartbeat tick=%llu speechCalls=%ld speechLogged=%ld lookupCalls=%ld radioLogged=%ld stdLogged=%ld scanAvgUs=%lld scanMaxUs=%lld scanActiveMax=%ld",
                    (unsigned long long)tick, g_hookCalls, g_hookLogged, g_lookupCalls, g_lookupLogged, g_lookupStdLogged,
                    scanRuns ? (long long)(scanSumUs / scanRuns) : 0LL, (long long)scanMaxUs, (long)scanActiveMax);
        // 空闲时和原来完全一样：一次 scriptWaitMs(500)，每 500ms 只读一次聚焦开关，不查镜头 native。
        // 只有检测到聚焦开启时，才在按住期间按 4×125ms 采样镜头（8Hz）并写 aim；松开后 125ms 内退出，
        // 回到 500ms 空闲节奏。这样平时不增加任何唤醒/查询，也不会把重查询带起来。
        if (camNative && focusFileOn()) {
            static bool wasFocusOn = false;
            if (!wasFocusOn) {
                wasFocusOn = true;
                pollCamRot(N_CAMROT);
                float lyaw = 0, lpitch = 0, lfx = 0, lfy = 0;
                if (getCamRot(&lyaw, &lpitch, &lfx, &lfy))
                    logLine("CAMROT yaw=%.3f pitch=%.3f fx=%.3f fy=%.3f", lyaw, lpitch, lfx, lfy);
            }
            bool stillOn = true;
            for (int k = 0; k < 4; ++k) {
                if (pollCamRot(N_CAMROT)) {
                    writeAim();
                }
                scriptWaitMs(125);
                stillOn = focusFileOn();
                if (!stillOn) break;   // 松开立即回空闲，不等满 500ms
            }
            // 松开后立刻删掉方向文件：下一轮聚焦在探针拿到新方向前不做过滤，不会拿上次的旧方向误判
            if (!stillOn && g_aimPath[0]) DeleteFileW(g_aimPath);
            if (!stillOn) wasFocusOn = false;
        } else {
            scriptWaitMs(500);
        }
    }
}

static bool fileExistsW(const wchar_t* p) {
    return p && p[0] && GetFileAttributesW(p) != INVALID_FILE_ATTRIBUTES;
}

static bool dirOfFile(const wchar_t* full, wchar_t* out, size_t cap) {
    if (!full || !full[0] || wcslen(full) >= cap) return false;
    wcscpy_s(out, cap, full);
    wchar_t* s = wcsrchr(out, L'\\');
    if (!s) s = wcsrchr(out, L'/');
    if (!s) return false;
    *s = 0;
    return true;
}

static bool gtaSubAlreadyRunning() {
    HANDLE snap = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
    if (snap == INVALID_HANDLE_VALUE) return false;
    PROCESSENTRY32W pe{};
    pe.dwSize = sizeof pe;
    bool found = false;
    if (Process32FirstW(snap, &pe)) {
        do {
            if (_wcsicmp(pe.szExeFile, L"GtaSubNative.exe") == 0 ||
                _wcsicmp(pe.szExeFile, L"GtaSub.exe") == 0) {
                found = true;
                break;
            }
        } while (Process32NextW(snap, &pe));
    }
    CloseHandle(snap);
    return found;
}

static void launchGtaSubAt(const wchar_t* exe) {
    if (gtaSubAlreadyRunning()) {
        logLine("AUTOLAUNCH skip already running");
        return;
    }
    wchar_t wd[MAX_PATH]{};
    wcscpy_s(wd, MAX_PATH, exe);
    wchar_t* s2 = wcsrchr(wd, L'\\');
    if (s2) *s2 = 0;
    STARTUPINFOW si{};
    si.cb = sizeof si;
    PROCESS_INFORMATION pi{};
    wchar_t cmd[MAX_PATH + 8]{};
    swprintf_s(cmd, MAX_PATH + 8, L"\"%s\"", exe);
    if (CreateProcessW(exe, cmd, nullptr, nullptr, FALSE, 0, nullptr, wd, &si, &pi)) {
        logLine("AUTOLAUNCH GtaSub pid=%lu exe=%ls dcomp=0", pi.dwProcessId, exe);
        CloseHandle(pi.hThread);
        CloseHandle(pi.hProcess);
        return;
    }
    DWORD createErr = GetLastError();
    logLine("AUTOLAUNCH fail err=%lu exe=%ls", createErr, exe);
    SHELLEXECUTEINFOW sei{};
    sei.cbSize = sizeof sei;
    sei.fMask = SEE_MASK_NOCLOSEPROCESS;
    sei.lpVerb = L"open";
    sei.lpFile = exe;
    sei.lpDirectory = wd;
    sei.nShow = SW_SHOWNORMAL;
    if (ShellExecuteExW(&sei)) {
        logLine("AUTOLAUNCH ShellExecute ok exe=%ls", exe);
        if (sei.hProcess) CloseHandle(sei.hProcess);
    } else {
        logLine("AUTOLAUNCH ShellExecute fail err=%lu exe=%ls", GetLastError(), exe);
    }
}

static DWORD WINAPI launchGtaSubThread(LPVOID) {
    // 加载本 ASI 时顺带拉起字幕界面（GtaSub 是独立进程，不能在游戏进程里跑）。
    // 不限定 VODKA：按 ASI 所在目录、所在进程目录逐级向上找 GtaSub\GtaSubNative.exe、
    // mods\GtaSub\GtaSubNative.exe（Tequila native / VISE / 常见 mods 布局）或
    // GtaSubNative.exe，再回退旧外挂 GtaSub.exe；也支持 GAMESUB_EXE 直接指定 exe 路径。
    Sleep(500);
    wchar_t exe[MAX_PATH]{};
    wchar_t envExe[MAX_PATH]{};
    DWORD en = GetEnvironmentVariableW(L"GAMESUB_EXE", envExe, MAX_PATH);
    if (en > 0 && en < MAX_PATH && fileExistsW(envExe)) wcscpy_s(exe, MAX_PATH, envExe);
    wchar_t modPath[MAX_PATH]{};
    DWORD modN = GetModuleFileNameW(g_module, modPath, MAX_PATH);
    wchar_t procPath[MAX_PATH]{};
    DWORD procN = GetModuleFileNameW(nullptr, procPath, MAX_PATH);
    if (!exe[0]) {
        wchar_t bases[16][MAX_PATH]{};
        int nb = 0;
        auto addBase = [&](const wchar_t* d) {
            if (!d || !d[0] || nb >= 16) return;
            for (int i = 0; i < nb; ++i) if (_wcsicmp(bases[i], d) == 0) return;
            wcscpy_s(bases[nb++], MAX_PATH, d);
        };
        wchar_t pd[MAX_PATH]{};
        if (modN && modN < MAX_PATH && dirOfFile(modPath, pd, MAX_PATH)) addBase(pd);
        wchar_t procDir[MAX_PATH]{};
        if (procN && procN < MAX_PATH && dirOfFile(procPath, procDir, MAX_PATH)) addBase(procDir);
        wchar_t cwd[MAX_PATH]{};
        DWORD cn = GetCurrentDirectoryW(MAX_PATH, cwd);
        if (cn > 0 && cn < MAX_PATH) addBase(cwd);
        auto addParents = [&](const wchar_t* start) {
            wchar_t cur[MAX_PATH]{};
            if (!start || !start[0] || wcslen(start) >= MAX_PATH) return;
            wcscpy_s(cur, MAX_PATH, start);
            for (int up = 0; up < 3; ++up) {
                wchar_t* s = wcsrchr(cur, L'\\');
                if (!s || s == cur + 2) break;
                *s = 0;
                addBase(cur);
            }
        };
        if (pd[0]) addParents(pd);
        if (procDir[0]) addParents(procDir);
        const wchar_t* rels[] = {
            L"GtaSub\\GtaSubNative.exe",
            L"GtaSub\\GtaSub.exe",
            L"mods\\GtaSub\\GtaSubNative.exe",
            L"mods\\GtaSub\\GtaSub.exe",
            L"native\\mods\\GtaSub\\GtaSubNative.exe",
            L"GtaSubNative.exe",
            L"GtaSub.exe"
        };
        const int relCount = (int)(sizeof(rels) / sizeof(rels[0]));
        for (int i = 0; i < nb && !exe[0]; ++i) {
            for (int j = 0; j < relCount; ++j) {
                wchar_t cand[MAX_PATH]{};
                swprintf_s(cand, MAX_PATH, L"%s\\%s", bases[i], rels[j]);
                if (fileExistsW(cand)) { wcscpy_s(exe, MAX_PATH, cand); break; }
            }
        }
    }
    if (exe[0]) launchGtaSubAt(exe);
    else logLine("AUTOLAUNCH exe not found asi=%ls proc=%ls", modPath, procPath);
    return 0;
}

static bool claimProcessInstance() {
    wchar_t name[96]{};
    swprintf_s(name, L"Local\\GtaSub.AudioProbe.Instance.%lu", GetCurrentProcessId());
    HANDLE m = CreateMutexW(nullptr, FALSE, name);
    if (!m) return true;  // 拿不到互斥体就放行，别把正常加载挡住
    if (GetLastError() == ERROR_ALREADY_EXISTS) {
        CloseHandle(m);
        return false;
    }
    g_instanceMutex = m;  // 进程存活期间一直持有
    return true;
}

static bool resolveViceHookApi() {
    HMODULE vh = GetModuleHandleW(L"ViceHook.dll");
    auto pSR = vh ? (void (*)(HMODULE, void (*)()))GetProcAddress(vh, "scriptRegister") : nullptr;
    auto pSW = vh ? (void (*)(DWORD))GetProcAddress(vh, "scriptWait") : nullptr;
    auto pNI = vh ? (void (*)(uint64_t))GetProcAddress(vh, "nativeInit") : nullptr;
    auto pNP = vh ? (void (*)(uint64_t))GetProcAddress(vh, "nativePush64") : nullptr;
    auto pNC = vh ? (uint64_t* (*)())GetProcAddress(vh, "nativeCall") : nullptr;
    auto pNE = vh ? (BOOL (*)(uint64_t))GetProcAddress(vh, "nativeExists") : nullptr;
    if (!(pSR && pSW && pNI && pNP && pNC && pNE)) return false;
    pScriptRegister = pSR;
    pScriptWait = pSW;
    pNativeInit = pNI;
    pNativePush64 = pNP;
    pNativeCall = pNC;
    pNativeExists = pNE;
    return true;
}

static DWORD WINAPI waitForViceHookThread(LPVOID) {
    // Tequila native 等启动器可能先加载我们的入口、后加载 ViceHook.dll；一直等到进程退出，
    // 期间每 1 秒查一次导出，ViceHook 一出现就注册探针，不再限定等待时间。
    for (int i = 0; ; ++i) {
        if (InterlockedCompareExchange(&g_scriptStarted, 0, 0) != 0) return 0;
        if (resolveViceHookApi()) {
            if (InterlockedCompareExchange(&g_scriptStarted, 1, 0) == 0) {
                logLine("ViceHook loader detected after wait; registering ViceHook script");
                pScriptRegister(g_module, scriptMain);
            }
            return 0;
        }
        Sleep(i < 20 ? 50 : 1000);
    }
}

BOOL APIENTRY DllMain(HMODULE module, DWORD reason, LPVOID) {
    if (reason == DLL_PROCESS_ATTACH) {
        g_module = module;
        DisableThreadLibraryCalls(module);
        InitializeCriticalSection(&g_logLock);
        g_primaryInstance = claimProcessInstance();
        logLine("GtaSub.asi loaded: instance=%s", g_primaryInstance ? "primary" : "secondary");
        if (!g_primaryInstance) {
            logLine("another GtaSub.asi copy already active in this process; skipping launch/register");
            return TRUE;
        }
        HANDLE th = CreateThread(nullptr, 0, launchGtaSubThread, nullptr, 0, nullptr);
        if (th) CloseHandle(th);
        HANDLE xt = CreateThread(nullptr, 0, xgain::diagnosticThread, nullptr, 0, nullptr);
        if (xt) CloseHandle(xt);
        if (resolveViceHookApi()) {
            if (InterlockedCompareExchange(&g_scriptStarted, 1, 0) == 0) {
                logLine("ViceHook loader detected; registering ViceHook script");
                pScriptRegister(module, scriptMain);
            }
        } else {
            logLine("ViceHook exports not present yet; wait thread started, still accepting VISE vise_plugin_init");
            HANDLE wt = CreateThread(nullptr, 0, waitForViceHookThread, nullptr, 0, nullptr);
            if (wt) CloseHandle(wt);
        }
    }
    return TRUE;
}

static void VISE_CALL viseScriptEntry(void*) {
    if (InterlockedCompareExchange(&g_scriptStarted, 1, 0) != 0) return;
    scriptMain();
}

static const char kVisePluginName[] = "GtaSub AudioProbe";
static const char kVisePluginVersion[] = "1.6.9";
static const char kVisePluginAuthor[] = "GtaSub";

VISE_PLUGIN_ENTRY(const vise_host_api_v1* host, vise_plugin_info_v1* info) {
    if (info) {
        info->size = (uint32_t)sizeof(*info);
        info->abi_major = VISE_ABI_MAJOR;
        info->abi_minor = VISE_ABI_MINOR;
        info->name.data = kVisePluginName;
        info->name.len = sizeof(kVisePluginName) - 1;
        info->version.data = kVisePluginVersion;
        info->version.len = sizeof(kVisePluginVersion) - 1;
        info->author.data = kVisePluginAuthor;
        info->author.len = sizeof(kVisePluginAuthor) - 1;
    }
    if (!vise_host_compatible(host)) {
        logLine("VISE init rejected: host ABI incompatible");
        return VISE_ERR_ABI_MISMATCH;
    }
    if (!host->register_script || !host->script_wait || !host->invoke_native || !host->target_image) {
        logLine("VISE init rejected: required host APIs missing");
        return VISE_ERR_NOT_SUPPORTED;
    }
    if (!g_primaryInstance) {
        logLine("VISE init: another GtaSub.asi copy already active; skipping second registration");
        return VISE_OK;
    }
    if (InterlockedCompareExchange(&g_scriptStarted, 0, 0) != 0) {
        logLine("VISE init: script already started by ViceHook, skipping second registration");
        return VISE_OK;
    }
    g_viseHost = host;
    g_viseMode = true;
    vise_handle_t handle{};
    vise_status_t st = host->register_script(host->ctx, &viseScriptEntry, nullptr, &handle);
    if (st != VISE_OK) {
        logLine("VISE register_script failed: status=%d (%s)", (int)st, vise_status_name(st));
        g_viseMode = false;
        g_viseHost = nullptr;
        return st;
    }
    logLine("VISE plugin init ok: abi=%u.%u script_handle=%u", (unsigned)host->abi_major,
            (unsigned)host->abi_minor, handle.id);
    return VISE_OK;
}

VISE_PLUGIN_SHUTDOWN(const vise_host_api_v1*) {
    logLine("VISE plugin shutdown");
}
