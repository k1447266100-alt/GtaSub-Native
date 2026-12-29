// Offline harness: dlopens libgtasub.so with a fake PengVIn host and fake title image.
#include <cstdio>
#include <cstdint>
#include <cstring>
#include <cstdlib>
#include <cmath>
#include <string>
#include <dlfcn.h>
#include <sys/mman.h>
#include <unistd.h>
#include "pengvin_mod.h"

static uintptr_t g_base;
static uintptr_t g_fakeObj;
static uintptr_t* g_fakeData;
static int g_frame = 0;

static bool host_install_detour(uintptr_t, uintptr_t, const uint8_t*, size_t, uintptr_t, uintptr_t*) {
    return false; // force inline-patch fallback in this harness
}
static bool host_exists(uint64_t) { return true; }
static bool host_invoke(uint64_t hash, const uint64_t*, size_t, uint64_t* out, size_t cap) {
    if (cap < 4) return false;
    if (hash == 0x6C660BB25792A0F9ULL) { // GET_ENTITY_COORDS -> player pos (10,20,30)
        float v[3] = { 10.f, 20.f, 30.f };
        out[0] = 0; memcpy(&out[0], v, 8);
        out[1] = 0; memcpy(&out[1], &v[2], 4);
        return true;
    }
    if (hash == 0xA7D6A859FDAD2D4AULL) { // CAMROT
        float v[3] = { 0.f, 0.f, 0.f };
        memcpy(&out[0], v, 8); memcpy(&out[1], &v[2], 4);
        return true;
    }
    if (hash == 0x6471f11ff69d8a77ULL) { out[0] = 0x11223344; return true; }
    // Fake law state: wanted=2, found=1, incident=1, dispatch=1, witnesses=1, arrested=0.
    if (hash == 0xAD75FD1766BA5C1DULL || hash == 0xEA75345552BFE39CULL ||
        hash == 0xEBE3619BEB718537ULL || hash == 0xD7790B74961E7E88ULL) {
        out[0] = (hash == 0xD7790B74961E7E88ULL) ? 1 : 1;
        return true;
    }
    if (hash == 0xF6740262543ACD06ULL) { out[0] = 2; return true; }      // wanted level
    if (hash == 0xB7E09B7422A029FEULL) { out[0] = 120; return true; }    // wanted score
    if (hash == 0xE206F7AA8E825DD7ULL) { out[0] = 0; return true; }      // seen (time since)
    if (hash == 0xBA0129776F5F60C5ULL) { out[0] = 0; return true; }      // arrested
    out[0] = 0; out[1] = 0; out[2] = 0; out[3] = 0;
    return true;
}
static uint64_t host_resolve(pengvin_utf8_t) { return 0x1234; }
static uint64_t g_imgKey = 0;
static int g_drawCount = 0;
static int32_t ov_load(uintptr_t, uint64_t key, const uint8_t* bytes, size_t len, uint32_t* w, uint32_t* h) {
    g_imgKey = key; *w = 100; *h = 50;
    fprintf(stdout, "HARNESS overlay load key=%llu bytes=%zu\n", (unsigned long long)key, len);
    return len > 0 ? 1 : 0;
}
static int host_draw(uintptr_t, uint64_t key, float x, float y, float w, float h, float, float, float, float, int32_t) {
    g_drawCount++;
    if (g_drawCount <= 4) fprintf(stdout, "HARNESS overlay draw key=%llu x=%.1f y=%.1f w=%.1f h=%.1f\n",
                                 (unsigned long long)key, x, y, w, h);
    return 1;
}
static int host_release(uintptr_t, uint64_t key) {
    fprintf(stdout, "HARNESS overlay release key=%llu\n", (unsigned long long)key);
    return 1;
}

struct FakeCfg {
    int type = 0; // 0 bool, 1 int, 2 float, 3 button
    std::string key;
    bool b = false;
    int64_t i = 0;
    double f = 0.0;
    pengvin_config_bool_fn bc = nullptr;
    pengvin_config_int_fn ic = nullptr;
    pengvin_config_float_fn fc = nullptr;
    pengvin_config_button_fn btn = nullptr;
    uintptr_t user = 0;
};
static FakeCfg g_cfgs[64];
static int g_cfg_count = 0;

static pengvin_config_id_t cfg_reg_bool(uintptr_t, pengvin_utf8_t key, pengvin_utf8_t, pengvin_utf8_t, bool def, pengvin_config_bool_fn cb, uintptr_t user) {
    int idx = g_cfg_count++;
    FakeCfg& c = g_cfgs[idx];
    c.type = 0; c.key.assign((const char*)key.data, key.len); c.b = def; c.bc = cb; c.user = user;
    fprintf(stdout, "HARNESS cfg bool key=%s default=%d id=%d\n", c.key.c_str(), (int)def, idx + 1);
    return (pengvin_config_id_t)(idx + 1);
}
static pengvin_config_id_t cfg_reg_int(uintptr_t, pengvin_utf8_t key, pengvin_utf8_t, pengvin_utf8_t, int64_t def, int64_t, int64_t, int64_t, pengvin_config_int_fn cb, uintptr_t user) {
    int idx = g_cfg_count++;
    FakeCfg& c = g_cfgs[idx];
    c.type = 1; c.key.assign((const char*)key.data, key.len); c.i = def; c.ic = cb; c.user = user;
    fprintf(stdout, "HARNESS cfg int key=%s default=%lld id=%d\n", c.key.c_str(), (long long)def, idx + 1);
    return (pengvin_config_id_t)(idx + 1);
}
static pengvin_config_id_t cfg_reg_float(uintptr_t, pengvin_utf8_t key, pengvin_utf8_t, pengvin_utf8_t, double def, double, double, double, pengvin_config_float_fn cb, uintptr_t user) {
    int idx = g_cfg_count++;
    FakeCfg& c = g_cfgs[idx];
    c.type = 2; c.key.assign((const char*)key.data, key.len); c.f = def; c.fc = cb; c.user = user;
    fprintf(stdout, "HARNESS cfg float key=%s default=%.2f id=%d\n", c.key.c_str(), def, idx + 1);
    return (pengvin_config_id_t)(idx + 1);
}
static pengvin_config_id_t cfg_reg_button(uintptr_t, pengvin_utf8_t key, pengvin_utf8_t, pengvin_utf8_t, pengvin_config_button_fn cb, uintptr_t user) {
    int idx = g_cfg_count++;
    FakeCfg& c = g_cfgs[idx];
    c.type = 3; c.key.assign((const char*)key.data, key.len); c.btn = cb; c.user = user;
    fprintf(stdout, "HARNESS cfg button key=%s id=%d\n", c.key.c_str(), idx + 1);
    return (pengvin_config_id_t)(idx + 1);
}
static bool cfg_get_bool(uintptr_t, pengvin_config_id_t id) { return g_cfgs[id - 1].b; }
static bool cfg_set_bool(uintptr_t, pengvin_config_id_t id, bool v) {
    FakeCfg& c = g_cfgs[id - 1]; c.b = v; if (c.bc) c.bc(c.user, id, v); return true;
}
static int64_t cfg_get_int(uintptr_t, pengvin_config_id_t id) { return g_cfgs[id - 1].i; }
static bool cfg_set_int(uintptr_t, pengvin_config_id_t id, int64_t v) {
    FakeCfg& c = g_cfgs[id - 1]; c.i = v; if (c.ic) c.ic(c.user, id, v); return true;
}
static double cfg_get_float(uintptr_t, pengvin_config_id_t id) { return g_cfgs[id - 1].f; }
static bool cfg_set_float(uintptr_t, pengvin_config_id_t id, double v) {
    FakeCfg& c = g_cfgs[id - 1]; c.f = v; if (c.fc) c.fc(c.user, id, v); return true;
}
static uint32_t cfg_get_choice(uintptr_t, pengvin_config_id_t) { return 0; }
static bool cfg_set_choice(uintptr_t, pengvin_config_id_t, uint32_t) { return false; }
static pengvin_config_id_t cfg_reg_choice(uintptr_t, pengvin_utf8_t, pengvin_utf8_t, pengvin_utf8_t, const pengvin_utf8_t*, size_t, uint32_t, pengvin_config_choice_fn, uintptr_t) { return 0; }

static bool host_input_focus(uintptr_t, bool active) {
    fprintf(stdout, "HARNESS input focus=%d\n", (int)active);
    return true;
}
static void host_block_title(uintptr_t, uint32_t mask) {
    fprintf(stdout, "HARNESS block_title mask=%u\n", mask);
}
static void host_cursor_visible(uintptr_t, bool visible) {
    fprintf(stdout, "HARNESS cursor visible=%d\n", (int)visible);
}

static int g_toast_count = 0;
static void host_toast(uintptr_t, pengvin_utf8_t msg, uint32_t) {
    g_toast_count++;
    fprintf(stdout, "HARNESS toast: %.*s\n", (int)msg.len, (const char*)msg.data);
}

static pengvin_overlay_t makeSurface() {
    pengvin_overlay_t s{};
    s.size = sizeof(s); s.ctx = 7; s.width = 3840; s.height = 2160;
    s.image_load_memory = ov_load; s.image_draw_memory = host_draw; s.image_release_memory = host_release;
    return s;
}

int main(int argc, char** argv) {
    if (argc < 3) { fprintf(stderr, "usage: mock_host <libgtasub.so> <mod_dir>\n"); return 2; }
    size_t imgSize = 0x06000000ull;
    void* img = mmap((void*)0x200000000ull, imgSize, PROT_READ | PROT_WRITE | PROT_EXEC,
                     MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED, -1, 0);
    if (img == MAP_FAILED) { perror("mmap"); return 3; }
    g_base = (uintptr_t)img;
    // fake speech object & coords
    uint8_t* obj = (uint8_t*)calloc(1, 0x400);
    uint8_t* data = (uint8_t*)calloc(1, 0x1000);
    float pos[3] = { 15.0f, 25.0f, 30.0f }; // ~11m from player (10,20,30)
    memcpy(obj, pos, sizeof pos);
    uint32_t* sp = (uint32_t*)(data + 0xa30);
    sp[0] = 2037646;      // voice (matches a real police "request backup" cue)
    sp[1] = 0;            // alt
    sp[2] = 0;            // query
    sp[3] = 3385209060u;  // partial -> audio_candidate() == catalog stream 2096985
    sp[4] = 1;            // take
    sp[5] = 0;            // serial
    *(uint8_t**)(obj + 0x1c8) = data;
    g_fakeObj = (uintptr_t)obj; g_fakeData = (uintptr_t*)data;

    // speech target: expected prologue + restore + return fakeObj
    uint8_t* spTarget = (uint8_t*)(g_base + 0x051dc3c0);
    static const uint8_t speechExp[16] = {0x41,0x57,0x41,0x56,0x41,0x55,0x41,0x54,0x56,0x57,0x55,0x53,0x48,0x83,0xec,0x28};
    memcpy(spTarget, speechExp, 16);
    uint8_t* p = spTarget + 16;
    // add rsp,0x28; pop rbx; pop rbp; pop rdi; pop rsi; pop r12; pop r13; pop r14; pop r15; mov rax, imm64; ret
    const uint8_t restore[] = {0x48,0x83,0xc4,0x28, 0x5b, 0x5d, 0x5f, 0x5e, 0x41,0x5c, 0x41,0x5d, 0x41,0x5e, 0x41,0x5f, 0x48,0xB8};
    memcpy(p, restore, sizeof restore); p += sizeof restore;
    uint64_t fake = g_fakeObj; memcpy(p, &fake, 8); p += 8; *p++ = 0xC3;

    // lookup target: expected prologue + restore + return -1
    uint8_t* lkTarget = (uint8_t*)(g_base + 0x04fffb00);
    static const uint8_t lookupExp[16] = {0x56,0x57,0x53,0x48,0x83,0xec,0x20,0x44,0x89,0xc6,0x48,0x89,0xd7,0x48,0x89,0xcb};
    memcpy(lkTarget, lookupExp, 16);
    p = lkTarget + 16;
    const uint8_t restore2[] = {0x48,0x83,0xc4,0x20, 0x5b, 0x5f, 0x5e, 0x48,0xC7,0xC0,0xFF,0xFF,0xFF,0xFF, 0xC3};
    memcpy(p, restore2, sizeof restore2);

    void* lib = dlopen(argv[1], RTLD_NOW | RTLD_LOCAL);
    if (!lib) { fprintf(stderr, "dlopen: %s\n", dlerror()); return 4; }
    auto entry = (bool (*)(const pengvin_host_api_t*, pengvin_mod_callbacks_t*))dlsym(lib, "pengvin_mod_entry");
    if (!entry) { fprintf(stderr, "no entry: %s\n", dlerror()); return 5; }

    pengvin_host_api_t host{};
    host.abi_version = PENGVIN_MOD_ABI_VERSION;
    host.size = sizeof(host);
    host.title_base = g_base;
    const char* md = argv[2];
    host.mod_id = { (const uint8_t*)"gtasub", 6 };
    host.mod_dir = { (const uint8_t*)md, strlen(md) };
    host.ctx = 1;
    host.natives.resolve = host_resolve;
    host.natives.exists = host_exists;
    host.natives.invoke = host_invoke;
    host.hooks.install_detour = host_install_detour;
    host.toast = host_toast;
    host.input.ctx = 1;
    host.input.focus = host_input_focus;
    host.input.block_title = host_block_title;
    host.input.set_cursor_visible = host_cursor_visible;
    host.config.register_bool = cfg_reg_bool;
    host.config.register_int = cfg_reg_int;
    host.config.register_float = cfg_reg_float;
    host.config.register_choice = cfg_reg_choice;
    host.config.register_button = cfg_reg_button;
    host.config.get_bool = cfg_get_bool;
    host.config.set_bool = cfg_set_bool;
    host.config.get_int = cfg_get_int;
    host.config.set_int = cfg_set_int;
    host.config.get_float = cfg_get_float;
    host.config.set_float = cfg_set_float;
    host.config.get_choice = cfg_get_choice;
    host.config.set_choice = cfg_set_choice;
    pengvin_mod_callbacks_t cb{};
    cb.size = sizeof(cb);
    if (!entry(&host, &cb)) { fprintf(stderr, "entry returned false\n"); return 6; }
    if (!cb.tick || !cb.overlay) { fprintf(stderr, "callbacks missing tick=%p overlay=%p\n", (void*)cb.tick, (void*)cb.overlay); return 7; }
    // exercise the PengVIn settings bridge: toggle show_captions off then back on
    for (int i = 0; i < g_cfg_count; ++i) {
        if (g_cfgs[i].key == "show_captions") { cfg_set_bool(0, (pengvin_config_id_t)(i + 1), false); cfg_set_bool(0, (pengvin_config_id_t)(i + 1), true); }
    }

    // resume script fiber and give the sidecar worker time to boot (~3-4s)
    for (int i = 0; i < 450; ++i) {
        cb.tick(cb.user, (uint32_t)i, 0.016, true);
        usleep(10000);
    }
    { uint8_t* t = (uint8_t*)(g_base + 0x051dc3c0); fprintf(stdout, "HARNESS speech bytes: "); for (int i=0;i<12;i++) fprintf(stdout, "%02x ", t[i]); fprintf(stdout, "\n"); fflush(stdout); }
    auto spFn = (uintptr_t (__attribute__((ms_abi))*)(uintptr_t, uint32_t))(g_base + 0x051dc3c0);
    for (int i = 0; i < 14; ++i) {
        uintptr_t r = spFn(0xAAAAAAAAAAAAULL, 0);
        if (r != g_fakeObj) fprintf(stderr, "speech detour returned %llx expected %llx\n", (unsigned long long)r, (unsigned long long)g_fakeObj);
        usleep(15000);
    }
    fprintf(stdout, "HARNESS speech calls done\n"); fflush(stdout);
    auto lkFn = (int (__attribute__((ms_abi))*)(const uint32_t*, const uint32_t*, uint32_t))(g_base + 0x04fffb00);
    uint32_t hdr[16] = {0x54414441, 0xff020001, 0,0,0,0,0,0,0,0,0,0,0,0,0,0};
    int lr = lkFn(hdr, nullptr, 0x12345678);
    if (lr != -1) fprintf(stderr, "lookup detour returned %d expected -1\n", lr);
    for (int i = 0; i < 300; ++i) { cb.tick(cb.user, (uint32_t)(i+500), 0.016, true); usleep(10000); }

    // exercise Linux hotkeys (on_key callback): F7 twice restores, F9/F11 twice restore, F6 toggles demo on
    if (cb.on_key) {
        cb.on_key(cb.user, PENGVIN_VK_F7, true, 0, PENGVIN_MOD_SHIFT);
        cb.on_key(cb.user, PENGVIN_VK_F7, true, 0, PENGVIN_MOD_SHIFT);
        cb.on_key(cb.user, PENGVIN_VK_F9, true, 0, PENGVIN_MOD_SHIFT);
        cb.on_key(cb.user, PENGVIN_VK_F9, true, 0, PENGVIN_MOD_SHIFT);
        cb.on_key(cb.user, PENGVIN_VK_F11, true, 0, PENGVIN_MOD_SHIFT);
        cb.on_key(cb.user, PENGVIN_VK_F11, true, 0, PENGVIN_MOD_SHIFT);
        bool demo = cb.on_key(cb.user, PENGVIN_VK_F6, true, 0, PENGVIN_MOD_SHIFT);
        fprintf(stdout, "HARNESS on_key demo=%d\n", (int)demo);
        for (int i = 0; i < 20; ++i) { cb.tick(cb.user, (uint32_t)(i + 900), 0.016, true); usleep(10000); }
        bool layout = cb.on_key(cb.user, PENGVIN_VK_F5, true, 0, PENGVIN_MOD_SHIFT);
        bool consumed = cb.on_mouse ? cb.on_mouse(cb.user, 0, 0, 0, 1) : false;
        fprintf(stdout, "HARNESS on_key layout=%d on_mouse=%d\n", (int)layout, (int)consumed);
        for (int i = 0; i < 220; ++i) { cb.tick(cb.user, (uint32_t)(i + 950), 0.016, true); usleep(10000); }
    }
    // exercise overlay callback with current layers
    for (int i = 0; i < 5; ++i) {
        pengvin_overlay_t s = makeSurface();
        cb.overlay(cb.user, &s);
        usleep(10000);
    }
    fprintf(stdout, "HARNESS done draws=%d imgKey=%llu\n", g_drawCount, (unsigned long long)g_imgKey);
    return 0;
}
