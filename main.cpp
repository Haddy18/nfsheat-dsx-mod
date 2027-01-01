// NFSHeatDualSenseTriggers (DSX edition) - adaptive-trigger effects for Need for Speed Heat (PC)
//
// Port of the NFS 2015 DSX mod, based on kovapatrik's NFSDualSenseTriggers
// v0.5.0 (MIT). Reads the car's engine block through a pointer chain, derives
// trigger effects, and sends them to DSX as TriggerUpdate / Haptics packets
// instead of writing raw HID reports.
//
// The NFS Heat telemetry layout is not mapped yet. The map (pointer chain and
// field offsets) is read from NFSHeatDualSenseTriggers.ini ([Telemetry]) so it
// can be tried without a rebuild; see docs/nfs-heat-detection.md and
// tools/probe.py.
//
// Packets go through shared memory to NFSHeatDSXHelper.exe, a separate process,
// because DSX ignores trigger packets sent from inside the game process.
// Run DSX with the Xbox (or PS4) profile for NFS Heat: the game sees one
// virtual pad and DSX applies the triggers to the DualSense.

#include <windows.h>

#include <cmath>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <cstdlib>
#include <string>
#include <algorithm>

#include "dsx_queue.h"

#ifndef NFSDST_VERSION
#define NFSDST_VERSION "0.3.1"
#endif

namespace {

// ---------------------------------------------------------------- logging / config
wchar_t g_dir[MAX_PATH];     // ...\scripts\  (folder of this .asi)
FILE* g_log = nullptr;

void logf(const char* fmt, ...) {
    if (!g_log) return;
    SYSTEMTIME t;
    GetLocalTime(&t);
    fprintf(g_log, "%02d:%02d:%02d.%03d ", t.wHour, t.wMinute, t.wSecond, t.wMilliseconds);
    va_list ap;
    va_start(ap, fmt);
    vfprintf(g_log, fmt, ap);
    va_end(ap);
    fputc('\n', g_log);
    fflush(g_log);
}

struct Config {
    int enabled = 1;
    // R2 / throttle
    int throttleMin = 1;          // resistance (0-8) when barely accelerating
    int throttleMax = 4;          // resistance at throttleFullAccel
    int throttleFullAccel = 8;    // m/s^2 (~0.8 g)
    int wheelspin = 1;            // 0 off, 1 extra resistance (F1 style), 2 vibration
    int wheelspinExtra = 3;       // extra resistance levels at full slip (mode 1)
    int wheelspinSlip = 15;       // slip ratio x100 where the wheelspin effect starts
    int wheelspinMinHz = 15, wheelspinMaxHz = 40;
    int revLimiter = 1;
    int revLimiterStart = 97;     // % of redline
    int revLimiterStrength = 2;
    int revLimiterHz = 30;
    // L2 / brake
    int brakeMin = 1;             // resistance (0-8) while rolling without braking
    int brakeMax = 7;             // resistance at brakeFullDecel
    int brakeFullDecel = 16;      // m/s^2 (NFS brakes reach ~-24 m/s^2)
    int brakeLock = 1;            // 0 off, 1 L2 stiffens when front wheels lock (F1 style), 2 ABS pulse
    int brakeLockMax = 8;         // resistance at full lock (mode 1)
    int brakeLockSlip = 15;       // negative slip ratio x100 where the wheel-lock effect starts
    int brakeLockMinHz = 12, brakeLockMaxHz = 35;
    // both triggers
    int shiftBlip = 1;
    int shiftBlipMs = 60;
    int shiftBlipStrength = 4;
    int shiftBlipHz = 20;
    int collision = 1;            // impact detection (rumble)
    int collisionTriggers = 0;    // 1 = also jolt the triggers on impact
    int collisionAccel = 30;      // m/s^2 jump away from the smoothed acceleration = impact
    int collisionMs = 300;
    int smoothing = 25;           // % of the new value blended in per update (100 = no smoothing)
    int effectHoldMs = 300;       // effects stay on this long after their condition ends
    // rumble motors
    int rumble = 1;
    int rumbleStrength = 100;     // % master volume
    int rumbleCollision = 100;
    int rumbleWheelspin = 50;
    int rumbleAbs = 60;
    int rumbleShift = 35;
    int rumbleEngine = 10;
    int hapticsPercent = 60;      // % scale when the rumble motors become DSX haptics
    // lightbar (R,G,B 0-255)
    int lightbar = 1;             // 1 = set the lightbar colour
    int lightbarBrightness = 120; // 0-255, scales the colour
    int lightIdle[3] = {0, 60, 140};
    int lightAccelLow[3] = {0, 200, 80};    // low RPM
    int lightAccelMid[3] = {255, 200, 0};   // mid RPM
    int lightAccelHigh[3] = {255, 0, 0};    // high RPM
    int lightBrake[3] = {220, 40, 30};
    int lightLimiter[3] = {255, 0, 0};      // at the rev limiter
    int lightLimiterBlink[3] = {255, 255, 255};
    int limiterBlink = 1;
    int limiterBlinkHz = 8;                 // 1-30
    // misc
    int updateHz = 60;
    int logTelemetry = 0;
};
Config g_cfg;

int clampi(int v, int lo, int hi) { return v < lo ? lo : (v > hi ? hi : v); }

int ini(const wchar_t* sec, const wchar_t* key, int def) {
    wchar_t path[MAX_PATH];
    swprintf(path, MAX_PATH, L"%lsNFSHeatDualSenseTriggers.ini", g_dir);
    return (int)GetPrivateProfileIntW(sec, key, def, path);
}

// Read "R,G,B" from the ini; leave the default in place if the line is missing or bad.
void iniColor(const wchar_t* sec, const wchar_t* key, int (&rgb)[3]) {
    wchar_t path[MAX_PATH], def[32], buf[64];
    swprintf(path, MAX_PATH, L"%lsNFSHeatDualSenseTriggers.ini", g_dir);
    swprintf(def, 32, L"%d,%d,%d", rgb[0], rgb[1], rgb[2]);
    GetPrivateProfileStringW(sec, key, def, buf, 64, path);
    int r = 0, g = 0, b = 0;
    wchar_t tail[16];
    if (swscanf(buf, L" %d , %d , %d %15ls", &r, &g, &b, tail) == 3) {
        rgb[0] = clampi(r, 0, 255);
        rgb[1] = clampi(g, 0, 255);
        rgb[2] = clampi(b, 0, 255);
    }
}

void loadConfig() {
    Config& c = g_cfg;
    c.enabled = ini(L"General", L"Enabled", c.enabled);
    c.updateHz = ini(L"General", L"UpdateHz", c.updateHz);
    c.logTelemetry = ini(L"General", L"LogTelemetry", c.logTelemetry);
    c.throttleMin = ini(L"Throttle", L"MinResistance", c.throttleMin);
    c.throttleMax = ini(L"Throttle", L"MaxResistance", c.throttleMax);
    c.throttleFullAccel = ini(L"Throttle", L"MaxResistanceAtAccel", c.throttleFullAccel);
    c.wheelspin = ini(L"Throttle", L"WheelspinMode", c.wheelspin);
    c.wheelspinExtra = ini(L"Throttle", L"WheelspinExtraResistance", c.wheelspinExtra);
    c.wheelspinSlip = ini(L"Throttle", L"WheelspinSlipPercent", c.wheelspinSlip);
    c.wheelspinMinHz = ini(L"Throttle", L"WheelspinMinFrequency", c.wheelspinMinHz);
    c.wheelspinMaxHz = ini(L"Throttle", L"WheelspinMaxFrequency", c.wheelspinMaxHz);
    c.revLimiter = ini(L"Throttle", L"RevLimiter", c.revLimiter);
    c.revLimiterStart = ini(L"Throttle", L"RevLimiterStartPercent", c.revLimiterStart);
    c.revLimiterStrength = ini(L"Throttle", L"RevLimiterStrength", c.revLimiterStrength);
    c.revLimiterHz = ini(L"Throttle", L"RevLimiterFrequency", c.revLimiterHz);
    c.brakeMin = ini(L"Brake", L"MinResistance", c.brakeMin);
    c.brakeMax = ini(L"Brake", L"MaxResistance", c.brakeMax);
    c.brakeFullDecel = ini(L"Brake", L"MaxResistanceAtDecel", c.brakeFullDecel);
    c.brakeLock = ini(L"Brake", L"WheelLockMode", c.brakeLock);
    c.brakeLockMax = ini(L"Brake", L"WheelLockResistance", c.brakeLockMax);
    c.brakeLockSlip = ini(L"Brake", L"AbsSlipPercent", c.brakeLockSlip);
    c.brakeLockMinHz = ini(L"Brake", L"AbsMinFrequency", c.brakeLockMinHz);
    c.brakeLockMaxHz = ini(L"Brake", L"AbsMaxFrequency", c.brakeLockMaxHz);
    c.shiftBlip = ini(L"Effects", L"ShiftBlip", c.shiftBlip);
    c.shiftBlipMs = ini(L"Effects", L"ShiftBlipMs", c.shiftBlipMs);
    c.shiftBlipStrength = ini(L"Effects", L"ShiftBlipStrength", c.shiftBlipStrength);
    c.shiftBlipHz = ini(L"Effects", L"ShiftBlipFrequency", c.shiftBlipHz);
    c.collision = ini(L"Effects", L"CollisionRumble", c.collision);
    c.collisionTriggers = ini(L"Effects", L"CollisionTriggerJolt", c.collisionTriggers);
    c.collisionAccel = ini(L"Effects", L"CollisionThreshold", c.collisionAccel);
    c.collisionMs = ini(L"Effects", L"CollisionMs", c.collisionMs);
    c.smoothing = ini(L"Effects", L"SmoothingPercent", c.smoothing);
    c.effectHoldMs = ini(L"Effects", L"EffectHoldMs", c.effectHoldMs);
    c.rumble = ini(L"Rumble", L"Enabled", c.rumble);
    c.rumbleStrength = ini(L"Rumble", L"MasterPercent", c.rumbleStrength);
    c.rumbleCollision = ini(L"Rumble", L"CollisionPercent", c.rumbleCollision);
    c.rumbleWheelspin = ini(L"Rumble", L"WheelspinPercent", c.rumbleWheelspin);
    c.rumbleAbs = ini(L"Rumble", L"AbsPercent", c.rumbleAbs);
    c.rumbleShift = ini(L"Rumble", L"ShiftPercent", c.rumbleShift);
    c.rumbleEngine = ini(L"Rumble", L"EnginePercent", c.rumbleEngine);
    c.hapticsPercent = clampi(ini(L"Rumble", L"HapticsPercent", c.hapticsPercent), 0, 200);
    c.lightbar = ini(L"Lightbar", L"Enabled", c.lightbar);
    c.lightbarBrightness = clampi(ini(L"Lightbar", L"Brightness", c.lightbarBrightness), 0, 255);
    iniColor(L"Lightbar", L"IdleColor", c.lightIdle);
    iniColor(L"Lightbar", L"AccelLowColor", c.lightAccelLow);
    iniColor(L"Lightbar", L"AccelMidColor", c.lightAccelMid);
    iniColor(L"Lightbar", L"AccelHighColor", c.lightAccelHigh);
    iniColor(L"Lightbar", L"BrakeColor", c.lightBrake);
    iniColor(L"Lightbar", L"LimiterColor", c.lightLimiter);
    iniColor(L"Lightbar", L"LimiterBlinkColor", c.lightLimiterBlink);
    c.limiterBlink = ini(L"Lightbar", L"LimiterBlink", c.limiterBlink);
    c.limiterBlinkHz = clampi(ini(L"Lightbar", L"LimiterBlinkHz", c.limiterBlinkHz), 1, 30);
}

float clampf(float v, float lo, float hi) { return v < lo ? lo : (v > hi ? hi : v); }
// linear map of v from [a,b] to [c,d], clamped
float mapf(float v, float a, float b, float c, float d) {
    if (b == a) return d;
    return c + (d - c) * clampf((v - a) / (b - a), 0.f, 1.f);
}

// ---------------------------------------------------------------- trigger effects
// Same 11-byte effect blocks as the original mod; converted to DSX trigger
// modes before sending.
struct Effect {
    uint8_t b[11] = {};
    bool operator==(const Effect& o) const { return memcmp(b, o.b, 11) == 0; }
    bool operator!=(const Effect& o) const { return !(*this == o); }
};

Effect effOff() {
    Effect e;
    e.b[0] = 0x05;
    return e;
}

// Resistance from `position` (0-9) to the end, strength 1-8.
Effect effFeedback(int position, int strength) {
    if (strength <= 0) return effOff();
    position = clampi(position, 0, 9);
    strength = clampi(strength, 1, 8);
    uint32_t force = 0;
    uint16_t active = 0;
    for (int i = position; i < 10; ++i) {
        force |= (uint32_t)((strength - 1) & 7) << (3 * i);
        active |= (uint16_t)(1u << i);
    }
    Effect e;
    e.b[0] = 0x21;
    e.b[1] = active & 0xFF;
    e.b[2] = active >> 8;
    e.b[3] = force & 0xFF;
    e.b[4] = (force >> 8) & 0xFF;
    e.b[5] = (force >> 16) & 0xFF;
    e.b[6] = (force >> 24) & 0xFF;
    return e;
}

// Vibration from `position` (0-9), amplitude 1-8, frequency in Hz (1-255).
Effect effVibration(int position, int amplitude, int hz) {
    if (amplitude <= 0 || hz <= 0) return effOff();
    position = clampi(position, 0, 9);
    amplitude = clampi(amplitude, 1, 8);
    uint32_t amp = 0;
    uint16_t active = 0;
    for (int i = position; i < 10; ++i) {
        amp |= (uint32_t)((amplitude - 1) & 7) << (3 * i);
        active |= (uint16_t)(1u << i);
    }
    Effect e;
    e.b[0] = 0x26;
    e.b[1] = active & 0xFF;
    e.b[2] = active >> 8;
    e.b[3] = amp & 0xFF;
    e.b[4] = (amp >> 8) & 0xFF;
    e.b[5] = (amp >> 16) & 0xFF;
    e.b[6] = (amp >> 24) & 0xFF;
    e.b[9] = (uint8_t)clampi(hz, 1, 255);
    return e;
}

// ---------------------------------------------------------------- DSX output
// DSX Mod System protocol v1: JSON packets with Instructions.
//   TriggerUpdate (type 1): [controller, trigger(1 left / 2 right), mode, values...]
//     mode 20 = OFF
//     mode 21 = FEEDBACK: [start zone 0-9, strength 0-8]
//     mode 23 = VIBRATION: [start zone 0-9, amplitude 0-8, frequency 1-255]
//   Rumble (type 9): [controller, large motor 0-255, small motor 0-255, duration ms]
//   Haptics (type 10): [controller, waveform, frequency, ..., intensity, duration]
//   RGBUpdate (type 2): [controller, red, green, blue, brightness] lightbar colour
//   ResetToUserSettings (type 7): [controller] back to the DSX profile
#define DSX_MOD_ID "nfsheat-dsx"

struct DsxTrigger {
    int mode = 20;          // OFF by default
    int values[3] = {};
    int count = 0;
};

DsxTrigger toDsx(const Effect& e) {
    DsxTrigger t;
    if (e.b[0] == 0x21 || e.b[0] == 0x26) {
        uint16_t active = (uint16_t)(e.b[1] | (e.b[2] << 8));
        uint32_t bits = (uint32_t)e.b[3] | ((uint32_t)e.b[4] << 8) |
                        ((uint32_t)e.b[5] << 16) | ((uint32_t)e.b[6] << 24);
        int pos = -1;
        for (int i = 0; i < 10; ++i) {
            if (active & (1u << i)) { pos = i; break; }
        }
        int level = (int)(bits & 7) + 1;  // stored as strength-1
        if (pos >= 0) {
            if (e.b[0] == 0x21) {
                t.mode = 21;  // FEEDBACK
                t.values[0] = pos;
                t.values[1] = clampi(level, 1, 8);
                t.count = 2;
            } else if (e.b[9] > 0) {
                t.mode = 23;  // VIBRATION
                t.values[0] = pos;
                t.values[1] = clampi(level, 1, 8);
                t.values[2] = clampi(e.b[9], 1, 255);
                t.count = 3;
            }
        }
    }
    return t;
}

HANDLE g_mapping = nullptr;
DsxQueue* g_queue = nullptr;
wchar_t g_helper_path[MAX_PATH];
bool g_helper_started = false;

bool open_queue() {
    g_mapping = CreateFileMappingA(INVALID_HANDLE_VALUE, nullptr, PAGE_READWRITE, 0,
                                   sizeof(DsxQueue), DSX_QUEUE_NAME);
    if (!g_mapping) return false;
    g_queue = (DsxQueue*)MapViewOfFile(g_mapping, FILE_MAP_ALL_ACCESS, 0, 0, sizeof(DsxQueue));
    if (!g_queue) {
        CloseHandle(g_mapping);
        g_mapping = nullptr;
        return false;
    }
    g_queue->head = 0;
    g_queue->tail = 0;
    g_queue->connected = 0;
    g_queue->haptics = -1;
    g_queue->pid = (LONG)GetCurrentProcessId();
    g_queue->heartbeat = (LONG)GetTickCount();
    return true;
}

void find_helper() {
    HMODULE self = nullptr;
    if (!GetModuleHandleExA(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS |
                            GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                            (LPCSTR)&open_queue, &self))
        return;
    if (!GetModuleFileNameW(self, g_helper_path, MAX_PATH))
        return;
    wchar_t* slash = wcsrchr(g_helper_path, L'\\');
    if (!slash) { g_helper_path[0] = 0; return; }
    slash[1] = 0;
    wcscat(g_helper_path, L"NFSHeatDSXHelper.exe");
}

// Starts the helper detached, so the game is not its parent; a helper started
// inside the game's job produces no DSX effect.
void start_helper() {
    if (g_helper_started || !g_helper_path[0]) return;
    if (GetFileAttributesW(g_helper_path) == INVALID_FILE_ATTRIBUTES) {
        logf("helper missing: %ls", g_helper_path);
        return;
    }
    STARTUPINFOW si{};
    PROCESS_INFORMATION pi{};
    si.cb = sizeof(si);
    DWORD flags = CREATE_NO_WINDOW | CREATE_BREAKAWAY_FROM_JOB;
    if (!CreateProcessW(g_helper_path, nullptr, nullptr, nullptr, FALSE, flags,
                        nullptr, nullptr, &si, &pi)) {
        flags = CREATE_NO_WINDOW;
        if (!CreateProcessW(g_helper_path, nullptr, nullptr, nullptr, FALSE, flags,
                            nullptr, nullptr, &si, &pi)) {
            logf("helper start failed: %lu", GetLastError());
            return;
        }
    }
    logf("helper started, pid %lu", pi.dwProcessId);
    g_helper_started = true;
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
}

void dsx_send(const char* json) {
    if (!g_queue) return;
    g_queue->heartbeat = (LONG)GetTickCount();
    int length = (int)strlen(json);
    if (length <= 0 || length >= DSXQ_ENTRY) return;
    for (int spins = 0;; ++spins) {
        LONG head = g_queue->head;
        if (head - g_queue->tail < DSXQ_SLOTS) {
            memcpy(g_queue->entries[head % DSXQ_SLOTS], json, length + 1);
            g_queue->head = head + 1;
            return;
        }
        if (spins > 200) return;
        Sleep(1);
    }
}

struct Light {
    bool managed = false;   // 1 = the .ini enables the lightbar
    bool on = false;        // false = leave the DSX profile
    uint8_t r = 0, g = 0, b = 0, brightness = 0;
    bool operator==(const Light& o) const {
        return managed == o.managed && on == o.on && r == o.r && g == o.g && b == o.b &&
               brightness == o.brightness;
    }
    bool operator!=(const Light& o) const { return !(*this == o); }
};

void sendState(const Effect& r2, const Effect& l2, bool withRumble,
               uint8_t motorLeft, uint8_t motorRight,
               const Light& light, bool resetLight) {
    DsxTrigger right = toDsx(r2);
    DsxTrigger left = toDsx(l2);
    char packet[384];
    int used = snprintf(packet, sizeof(packet),
                        "{\"ModId\":\"" DSX_MOD_ID "\",\"Diagnostics\":true,\"Instructions\":[");
    // Right trigger R2 = 2, left trigger L2 = 1; controller 0 = first pad in DSX.
    used += snprintf(packet + used, sizeof(packet) - used,
                     "{\"Type\":1,\"Parameters\":[0,2,%d", right.mode);
    for (int i = 0; i < right.count && used > 0 && used < (int)sizeof(packet) - 8; ++i)
        used += snprintf(packet + used, sizeof(packet) - used, ",%d", right.values[i]);
    used += snprintf(packet + used, sizeof(packet) - used, "]}");
    used += snprintf(packet + used, sizeof(packet) - used,
                     ",{\"Type\":1,\"Parameters\":[0,1,%d", left.mode);
    for (int i = 0; i < left.count && used > 0 && used < (int)sizeof(packet) - 8; ++i)
        used += snprintf(packet + used, sizeof(packet) - used, ",%d", left.values[i]);
    used += snprintf(packet + used, sizeof(packet) - used, "]}");
    if (light.managed) {
        if (light.on) {
            // Lightbar colour: [controller, red, green, blue, brightness].
            used += snprintf(packet + used, sizeof(packet) - used,
                             ",{\"Type\":2,\"Parameters\":[0,%d,%d,%d,%d]}",
                             (int)light.r, (int)light.g, (int)light.b, (int)light.brightness);
        } else if (resetLight) {
            // Back to the DSX profile when the mod leaves gameplay.
            used += snprintf(packet + used, sizeof(packet) - used,
                             ",{\"Type\":7,\"Parameters\":[0]}");
        }
    }
    if (withRumble) {
        // 1500 ms lease; the worker resends on change and every second.
        // A pad with haptics (DualSense) gets Haptics (type 10, sine 80 Hz);
        // a pad without haptics (DualShock 4) gets Rumble (type 9).
        int haptics = g_queue ? g_queue->haptics : -1;
        if (haptics == 0) {
            used += snprintf(packet + used, sizeof(packet) - used,
                             ",{\"Type\":9,\"Parameters\":[0,%d,%d,1500]}",
                             (int)motorLeft, (int)motorRight);
        } else {
            int intensity = motorLeft > motorRight ? motorLeft : motorRight;
            // Softer conversion from the 0-255 rumble motors to DSX haptics:
            // the square curve keeps small effects subtle, then HapticsPercent
            // scales the result.
            intensity = (int)((long long)intensity * intensity / 255);
            intensity = clampi(intensity * g_cfg.hapticsPercent / 100, 0, 255);
            used += snprintf(packet + used, sizeof(packet) - used,
                             ",{\"Type\":10,\"Parameters\":[0,1,0,80,%d,1500]}",
                             intensity);
        }
    }
    if (used > 0 && used < (int)sizeof(packet) - 2) {
        snprintf(packet + used, sizeof(packet) - used, "]}");
        dsx_send(packet);
    }
}

// ---------------------------------------------------------------- game memory
// NeedForSpeedHeat.exe loads at 0x140000000 every time (no ASLR). The car data
// layout is not mapped yet. The map comes from the [Telemetry] section of
// NFSHeatDualSenseTriggers.ini so it can be changed without a rebuild:
//
//   Chain=0x2C431A0,0x28,0x468,0x4F00
//     module offset, then dereference offsets; the last one is the final
//     offset. Separate several chains with ';' (first one that resolves wins).
//   Rpm=0x0  Speed=0x80  Idle=-0x80  Redline=-0x78  Gear=-0x1C
//   Throttle=-0x14  WheelSpeed0=0x11C  WheelSlip0=0x120  WheelStride=0x18
//
// tools/probe.py finds these values while driving; docs/nfs-heat-detection.md
// explains what differs from NFS 2015.
constexpr uintptr_t kModuleBase = 0x140000000;
constexpr int kMaxChains = 16;
constexpr int kMaxChainLen = 8;

struct TelemetryMap {
    uint32_t chains[kMaxChains][kMaxChainLen] = {};
    int chainLen[kMaxChains] = {};
    int count = 0;
    int offRpm = 0, offSpeed = 0, offIdle = 0, offRedline = 0, offGear = 0, offThrottle = 0;
    int offBrake = 0;
    int offWheel0 = 0, offSlip0 = 0, wheelStride = 0;
};
TelemetryMap g_map;

int parseChain(const char* text, uint32_t* out, int cap) {
    int n = 0;
    const char* p = text;
    while (*p && n < cap) {
        while (*p == ' ' || *p == '\t' || *p == ',') ++p;
        if (!*p || *p == ';') break;
        char* end = nullptr;
        unsigned long v = strtoul(p, &end, 0);
        if (end == p) break;
        out[n++] = (uint32_t)v;
        p = end;
    }
    return n;
}

void loadTelemetryMap() {
    wchar_t path[MAX_PATH];
    swprintf(path, MAX_PATH, L"%lsNFSHeatDualSenseTriggers.ini", g_dir);
    wchar_t buf[512] = {};
    GetPrivateProfileStringW(L"Telemetry", L"Chain", L"", buf, 512, path);
    g_map.count = 0;
    const wchar_t* p = buf;
    while (*p && g_map.count < kMaxChains) {
        const wchar_t* semi = wcschr(p, L';');
        wchar_t part[512];
        size_t len = semi ? (size_t)(semi - p) : wcslen(p);
        if (len >= 512) len = 511;
        wmemcpy(part, p, len);
        part[len] = 0;
        char ascii[512];
        WideCharToMultiByte(CP_ACP, 0, part, -1, ascii, sizeof(ascii), nullptr, nullptr);
        int n = parseChain(ascii, g_map.chains[g_map.count], kMaxChainLen);
        if (n > 0) {
            g_map.chainLen[g_map.count] = n;
            g_map.count++;
        }
        if (!semi) break;
        p = semi + 1;
    }
    g_map.offRpm = ini(L"Telemetry", L"Rpm", 0);
    g_map.offSpeed = ini(L"Telemetry", L"Speed", 0);
    g_map.offIdle = ini(L"Telemetry", L"Idle", 0);
    g_map.offRedline = ini(L"Telemetry", L"Redline", 0);
    g_map.offGear = ini(L"Telemetry", L"Gear", 0);
    g_map.offThrottle = ini(L"Telemetry", L"Throttle", 0);
    g_map.offBrake = ini(L"Telemetry", L"Brake", 0);
    g_map.offWheel0 = ini(L"Telemetry", L"WheelSpeed0", 0);
    g_map.offSlip0 = ini(L"Telemetry", L"WheelSlip0", 0);
    g_map.wheelStride = ini(L"Telemetry", L"WheelStride", 0);
}

bool rd(uintptr_t addr, void* out, size_t n) {
    SIZE_T got = 0;
    return ReadProcessMemory(GetCurrentProcess(), (LPCVOID)addr, out, n, &got) && got == n;
}

uintptr_t resolve(const uint32_t* chain, int len) {
    if (len < 1) return 0;
    uintptr_t p = kModuleBase + chain[0];
    for (int i = 1; i < len; ++i) {
        uint64_t q = 0;
        if (!rd(p, &q, 8) || q < 0x10000 || q > 0x7FFFFFFFFFFFull) return 0;
        p = (uintptr_t)q + chain[i];
    }
    return p;
}

struct Telemetry {
    float rpm, speed, idle, redline, throttle, brake;
    uint32_t gear;
    float wheelSpeed[4], slip[4];
};

bool readTelemetry(uintptr_t e, Telemetry& t) {
    auto f = [&](int off) { float v = 0; return rd(e + off, &v, 4) ? v : 0.f; };
    t.idle = f(g_map.offIdle);
    t.redline = f(g_map.offRedline);
    if (!rd(e + g_map.offGear, &t.gear, 4)) return false;
    t.throttle = f(g_map.offThrottle);
    t.brake = g_map.offBrake ? f(g_map.offBrake) : 0.f;
    t.rpm = f(g_map.offRpm);
    t.speed = f(g_map.offSpeed);
    bool haveWheel = g_map.offWheel0 != 0;
    if (haveWheel) {
        for (int i = 0; i < 4; ++i) {
            float v = 0.f;
            if (!rd(e + g_map.offWheel0 + g_map.wheelStride * i, &v, 4) || !std::isfinite(v))
                haveWheel = false;
            t.wheelSpeed[i] = v;
        }
        if (!haveWheel)
            for (int i = 0; i < 4; ++i) t.wheelSpeed[i] = 0.f;
    }
    if (g_map.offSlip0) {
        for (int i = 0; i < 4; ++i)
            t.slip[i] = f(g_map.offSlip0 + g_map.wheelStride * i);
    } else if (haveWheel) {
        // NFS Heat stores no slip ratio: derive it from wheel speed (rad/s) and
        // car speed (m/s). Wheel radius ~0.36 m (GT-R, measured at steady speed).
        const float wheelRadius = 0.36f;
        float denom = std::fmax(std::fabs(t.speed), 1.0f);
        for (int i = 0; i < 4; ++i)
            t.slip[i] = (t.wheelSpeed[i] * wheelRadius - t.speed) / denom;
    } else {
        // Without wheel speeds there is no slip data (do not treat it as a
        // locked wheel), the same rule as the NFS Unbound mod.
        for (int i = 0; i < 4; ++i) t.slip[i] = 0.f;
    }
    // NFS Heat ranges: idle 846.768, redline 6795, gear 0=R 1=N 2=1st...,
    // speed in m/s (km/h = speed * 3.6), throttle 0..1.
    bool sane = t.idle > 300 && t.idle < 3000 && t.redline > 2000 && t.redline < 20000 &&
                t.gear <= 10 && t.rpm > 0 && t.rpm < t.redline * 1.3f &&
                std::isfinite(t.speed) && std::fabs(t.speed) < 150 &&
                std::isfinite(t.throttle) && t.throttle >= -0.1f && t.throttle <= 1.1f &&
                (!g_map.offBrake || (std::isfinite(t.brake) && t.brake >= -0.1f && t.brake <= 1.1f));
    return sane;
}

// ---------------------------------------------------------------- effect logic
struct Latch {
    bool on = false;
    ULONGLONG onSince = 0, offSince = 0;
    bool update(bool enter, bool stay, ULONGLONG now, int holdMs) {
        if (!on) {
            if (enter) {
                on = true;
                onSince = now;
                offSince = 0;
            }
        } else if (stay) {
            offSince = 0;
        } else if (!offSince) {
            offSince = now;
        } else if (now - offSince >= (ULONGLONG)holdMs) {
            on = false;
        }
        return on;
    }
};

struct State {
    Latch spin, lock, limiter, accelLatch;
    float spinK = 0, lockK = 0;             // smoothed effect intensities 0..1
    bool init = false;
    uint32_t lastGear = 1;
    float lastSpeed = 0, accel = 0;         // accel: smoothed m/s^2 (+ = speeding up)
    ULONGLONG lastTick = 0;
    ULONGLONG blipUntil = 0, impactUntil = 0;
    float impact = 0;                       // 0..1 strength of the last impact
    float thrRes = 0, brkRes = 0;           // smoothed resistances
    int thrLevel = 0, brkLevel = 0;         // integer levels actually sent (with hysteresis)
    // pause detection: physics values bit-identical for a while while moving
    uint32_t lastBits[3] = {};
    ULONGLONG frozenSince = 0;
};

struct Output {
    Effect r2, l2;
    uint8_t motorLeft = 0, motorRight = 0;
    Light light;
    const char* why = "";
    const char* lightName = "";
};

void computeEffects(const Telemetry& t, State& s, Output& o) {
    const Config& c = g_cfg;
    ULONGLONG now = GetTickCount64();
    o.r2 = effOff();
    o.l2 = effOff();
    o.motorLeft = o.motorRight = 0;
    o.light = Light{};
    o.light.managed = c.lightbar != 0;
    o.light.brightness = (uint8_t)clampi(c.lightbarBrightness, 0, 255);
    o.lightName = "reset";
    // Round each channel to a multiple of 4 so small RPM changes do not flood DSX.
    auto setLightRgb = [&](float r, float g, float b, const char* name) {
        auto q = [](float v) {
            int n = (int)std::lround(v);
            n = clampi(n, 0, 255);
            n = ((n + 2) / 4) * 4;
            return (uint8_t)clampi(n, 0, 255);
        };
        o.light.on = true;
        o.light.r = q(r);
        o.light.g = q(g);
        o.light.b = q(b);
        o.lightName = name;
    };
    auto setLight = [&](const int (&rgb)[3], const char* name) {
        setLightRgb((float)rgb[0], (float)rgb[1], (float)rgb[2], name);
    };

    float dt = s.init ? (float)(now - s.lastTick) / 1000.f : 0.f;
    float speed = std::fabs(t.speed);

    // --- pause / menu detection ------------------------------------------------
    uint32_t bits[3];
    memcpy(&bits[0], &t.rpm, 4);
    memcpy(&bits[1], &t.speed, 4);
    memcpy(&bits[2], &t.wheelSpeed[0], 4);
    bool same = s.init && memcmp(bits, s.lastBits, sizeof(bits)) == 0;
    memcpy(s.lastBits, bits, sizeof(bits));
    if (!same) s.frozenSince = 0;
    else if (!s.frozenSince) s.frozenSince = now;
    bool frozen = s.frozenSince && now - s.frozenSince > 250 && speed > 0.3f;

    // --- acceleration (m/s^2), with impact detection on the raw value ---------
    if (s.init && dt > 0.f && dt < 0.5f && !same) {
        float raw = (t.speed - s.lastSpeed) / dt;
        float jump = std::fabs(raw - s.accel);
        if (c.collision && jump > (float)c.collisionAccel && speed > 2.f) {
            s.impact = clampf(mapf(jump, (float)c.collisionAccel, (float)c.collisionAccel * 3.f, 0.35f, 1.f), 0.f, 1.f);
            s.impactUntil = now + (ULONGLONG)c.collisionMs;
        } else {
            s.accel += 0.2f * (clampf(raw, -30.f, 30.f) - s.accel);
        }
    }
    if (!same) {
        s.lastSpeed = t.speed;
        s.lastTick = now;
    }
    if (!s.init) {
        s.init = true;
        s.lastTick = now;
        s.lastSpeed = t.speed;
    }

    // gear changes between forward gears
    if (c.shiftBlip && t.gear >= 2 && s.lastGear >= 2 && t.gear != s.lastGear && speed > 1.f)
        s.blipUntil = now + (ULONGLONG)c.shiftBlipMs;
    s.lastGear = t.gear;

    bool idle = speed < 0.5f && t.throttle < 0.05f;
    if (frozen || idle) {
        s.thrRes = s.brkRes = 0;
        s.thrLevel = s.brkLevel = 0;
        s.spinK = s.lockK = 0;
        s.spin = s.lock = s.limiter = s.accelLatch = Latch{};
        o.why = frozen ? "paused" : "idle";
        if (!frozen && c.lightbar) setLight(c.lightIdle, "idle");
        return;
    }

    // slip ratios outside -1..1 only appear during crashes/spins: clamp them
    float slip[4];
    for (int i = 0; i < 4; ++i) slip[i] = std::isfinite(t.slip[i]) ? clampf(t.slip[i], -1.f, 1.f) : 0.f;
    float maxSpin = 0;
    for (int i = 0; i < 4; ++i) maxSpin = std::fmax(maxSpin, slip[i]);
    // brake lock: front wheels only (rear lock is usually the handbrake)
    float maxLock = std::fmax(0.f, std::fmax(-slip[0], -slip[1]));
    const float alpha = clampf(c.smoothing / 100.f, 0.01f, 1.f);
    float accelFwd = std::fmax(0.f, s.accel), decel = std::fmax(0.f, -s.accel);
    s.thrRes += alpha * (mapf(accelFwd, 0.f, (float)c.throttleFullAccel, (float)c.throttleMin, (float)c.throttleMax) - s.thrRes);
    s.brkRes += alpha * (mapf(decel, 0.f, (float)c.brakeFullDecel, (float)c.brakeMin, (float)c.brakeMax) - s.brkRes);

    bool impactNow = now < s.impactUntil, blip = now < s.blipUntil;
    bool impact = impactNow && c.collisionTriggers;  // trigger jolt (rumble uses impactNow)
    const float spinT = c.wheelspinSlip / 100.f, lockT = c.brakeLockSlip / 100.f;
    const float limitT = t.redline * (float)c.revLimiterStart / 100.f;
    bool spinning = c.wheelspin &&
        s.spin.update(t.throttle > 0.2f && maxSpin > spinT, t.throttle > 0.1f && maxSpin > spinT * 0.5f, now, c.effectHoldMs);
    bool braking = t.brake > 0.1f;
    bool locking = c.brakeLock &&
        s.lock.update(braking && speed > 3.f && s.accel < -1.f && maxLock > lockT,
                      t.brake > 0.05f && speed > 2.f && maxLock > lockT * 0.5f, now, c.effectHoldMs);
    bool limiter = s.limiter.update(t.rpm >= limitT && t.throttle > 0.5f, t.rpm >= limitT * 0.96f && t.throttle > 0.3f,
                                    now, c.effectHoldMs);
    bool accelerating = s.accelLatch.update(t.throttle > 0.1f || accelFwd > 1.0f,
                                            t.throttle > 0.05f || accelFwd > 0.5f, now, c.effectHoldMs);

    // intensities glide instead of jumping
    s.spinK += 0.15f * ((spinning ? mapf(maxSpin, spinT, 1.f, 0.f, 1.f) : 0.f) - s.spinK);
    s.lockK += 0.25f * ((locking ? mapf(maxLock, lockT, 1.f, 0.f, 1.f) : 0.f) - s.lockK);

    // --- R2 (throttle) ----------------------------------------------------------
    if (impact) {
        o.r2 = effVibration(0, (int)std::lround(mapf(s.impact, 0.f, 1.f, 4.f, 8.f)), 40);
        o.why = "impact";
    } else if (blip) {
        o.r2 = effVibration(0, c.shiftBlipStrength, c.shiftBlipHz);
        o.why = "shift";
    } else if (spinning && c.wheelspin == 2) {
        int amp = 2 + 2 * (int)std::lround(s.spinK * 2.f);
        int hz = c.wheelspinMinHz + (int)std::lround(s.spinK * 2.f) * (c.wheelspinMaxHz - c.wheelspinMinHz) / 2;
        o.r2 = effVibration(2, amp, hz);
        o.why = "wheelspin";
    } else if (c.revLimiter && limiter) {
        o.r2 = effVibration(4, c.revLimiterStrength, c.revLimiterHz);
        o.why = "limiter";
    } else {
        float target = s.thrRes + (spinning && c.wheelspin == 1 ? s.spinK * (float)c.wheelspinExtra : 0.f);
        if (std::fabs(target - (float)s.thrLevel) > 0.65f) s.thrLevel = clampi((int)std::lround(target), 0, 8);
        o.r2 = effFeedback(1, s.thrLevel);
        o.why = spinning ? "wheelspin" : "drive";
    }

    // --- L2 (brake) -------------------------------------------------------------
    if (impact) {
        o.l2 = effVibration(0, (int)std::lround(mapf(s.impact, 0.f, 1.f, 4.f, 8.f)), 40);
    } else if (locking && c.brakeLock == 2) {
        int step = (int)std::lround(s.lockK * 2.f);
        o.l2 = effVibration(3, 4 + 2 * step, c.brakeLockMinHz + step * (c.brakeLockMaxHz - c.brakeLockMinHz) / 2);
    } else {
        float target = s.brkRes;
        if (c.brakeLock == 1) target += s.lockK * std::fmax(0.f, (float)c.brakeLockMax - s.brkRes);
        if (std::fabs(target - (float)s.brkLevel) > 0.65f) s.brkLevel = clampi((int)std::lround(target), 0, 8);
        o.l2 = effFeedback(1, s.brkLevel);
    }

    // --- rumble motors ------------------------------------------------------------
    if (c.rumble) {
        float master = clampf(c.rumbleStrength / 100.f, 0.f, 2.f);
        float left = 0, right = 0;
        if (impactNow) {
            float fade = (float)(s.impactUntil - now) / (float)std::max(1, c.collisionMs);
            left = std::fmax(left, (0.5f + 0.5f * s.impact) * fade * c.rumbleCollision / 100.f);
            right = std::fmax(right, (0.3f + 0.7f * s.impact) * fade * c.rumbleCollision / 100.f);
        }
        if (blip) left = std::fmax(left, 0.6f * c.rumbleShift / 100.f);
        if (spinning)
            right = std::fmax(right, mapf(s.spinK, 0.f, 1.f, 0.2f, 0.8f) * c.rumbleWheelspin / 100.f);
        if (locking && ((now / 50) & 1)) left = std::fmax(left, 0.7f * c.rumbleAbs / 100.f);  // ~10 Hz on/off
        float rev = clampf((t.rpm - t.idle) / std::fmax(1.f, t.redline - t.idle), 0.f, 1.f);
        right = std::fmax(right, (0.05f + 0.25f * rev) * t.throttle * c.rumbleEngine / 100.f);
        o.motorLeft = (uint8_t)clampf(left * master * 255.f, 0.f, 255.f);
        o.motorRight = (uint8_t)clampf(right * master * 255.f, 0.f, 255.f);
    }

    // --- lightbar colour ---------------------------------------------------------
    if (c.lightbar) {
        if (limiter) {
            // At the cut: blink between the limiter colour and the blink colour.
            bool bright = true;
            if (c.limiterBlink) {
                ULONGLONG period = (ULONGLONG)(1000 / clampi(c.limiterBlinkHz, 1, 30));
                if (period < 2) period = 2;
                bright = ((now % period) * 2) < period;
            }
            if (bright) setLight(c.lightLimiter, "limiter");
            else setLight(c.lightLimiterBlink, "limiter");
        } else if (locking || braking || decel > 1.0f) {
            setLight(c.lightBrake, "brake");
        } else if (accelerating) {
            // Green at idle -> yellow at mid RPM -> red at the redline.
            float u = clampf((t.rpm - t.idle) / std::fmax(1.f, t.redline - t.idle), 0.f, 1.f);
            const int *lo = c.lightAccelLow, *mid = c.lightAccelMid, *hi = c.lightAccelHigh;
            float r, g, b;
            if (u <= 0.5f) {
                float k = u * 2.f;
                r = lo[0] + (mid[0] - lo[0]) * k;
                g = lo[1] + (mid[1] - lo[1]) * k;
                b = lo[2] + (mid[2] - lo[2]) * k;
            } else {
                float k = (u - 0.5f) * 2.f;
                r = mid[0] + (hi[0] - mid[0]) * k;
                g = mid[1] + (hi[1] - mid[1]) * k;
                b = mid[2] + (hi[2] - mid[2]) * k;
            }
            setLightRgb(r, g, b, "accel");
        } else {
            setLight(c.lightIdle, "idle");
        }
    }
}

// ---------------------------------------------------------------- worker
DWORD WINAPI worker(LPVOID) {
    logf("NFSHeatDualSenseTriggers %s started (DSX output)", NFSDST_VERSION);
    loadConfig();
    if (!g_cfg.enabled) {
        logf("disabled in NFSHeatDualSenseTriggers.ini");
        return 0;
    }
    loadTelemetryMap();
    if (!g_map.count) {
        logf("telemetry map not configured: set [Telemetry] Chain and field offsets in "
             "NFSHeatDualSenseTriggers.ini (run tools/probe.py while driving)");
        return 0;
    }
    if (open_queue()) {
        find_helper();
        logf("DSX queue ready, helper %ls", g_helper_path[0] ? g_helper_path : L"(none)");
        start_helper();
    } else {
        logf("DSX queue failed (error %lu); nothing will be sent", GetLastError());
    }
    State st;
    Effect curR2 = effOff(), curL2 = effOff();
    uint8_t curML = 0, curMR = 0;
    Light curLight;
    curLight.managed = g_cfg.lightbar != 0;
    curLight.brightness = (uint8_t)clampi(g_cfg.lightbarBrightness, 0, 255);
    ULONGLONG lastLightSend = 0;
    std::string lastLightName = "reset";
    const char* lastWhy = "";
    bool haveCar = false, sentOnce = false;
    uintptr_t block = 0;
    int chainUsed = -1;
    ULONGLONG lastSend = 0, lastResolve = 0, lastTelemetryLog = 0;
    const DWORD sleepMs = (DWORD)(1000 / clampi(g_cfg.updateHz, 10, 250));

    for (;;) {
        ULONGLONG now = GetTickCount64();

        Telemetry t{};
        bool ok = block && readTelemetry(block, t);
        if (!ok && now - lastResolve > 500) {
            lastResolve = now;
            block = 0;
            for (int i = 0; i < g_map.count; ++i) {
                uintptr_t e = resolve(g_map.chains[i], g_map.chainLen[i]);
                if (e && readTelemetry(e, t)) {
                    block = e;
                    if (chainUsed != i) logf("car data found via chain %d at %p (idle %.0f, redline %.0f)", i, (void*)e, t.idle, t.redline);
                    chainUsed = i;
                    ok = true;
                    break;
                }
            }
        }
        if (ok != haveCar) {
            logf(ok ? "car data available" : "no car data (menu/loading): triggers released");
            haveCar = ok;
            st = State{};
        }

        Output out;
        out.r2 = effOff();
        out.l2 = effOff();
        out.why = "no car";
        out.light.managed = g_cfg.lightbar != 0;
        out.light.brightness = (uint8_t)clampi(g_cfg.lightbarBrightness, 0, 255);
        out.lightName = "reset";
        if (ok) computeEffects(t, st, out);
        if (strcmp(out.why, lastWhy) != 0 && (!strcmp(out.why, "idle") || !strcmp(out.why, "paused") ||
                                               !strcmp(out.why, "no car") || !strcmp(lastWhy, "idle") ||
                                               !strcmp(lastWhy, "paused") || !strcmp(lastWhy, "no car"))) {
            logf("state: %s", out.why);
        }
        lastWhy = out.why;

        if (g_cfg.logTelemetry && ok && now - lastTelemetryLog > 500) {
            lastTelemetryLog = now;
            logf("%-9s %3.0f km/h rpm %4.0f/%4.0f gear %u thr %.2f brk %.2f acc %+5.1f slip %+.2f %+.2f %+.2f %+.2f -> R2 %02X/%u L2 %02X/%u rumble %u/%u light %s",
                 out.why, t.speed * 3.6f, t.rpm, t.redline, t.gear, t.throttle, t.brake, st.accel,
                 t.slip[0], t.slip[1], t.slip[2], t.slip[3], out.r2.b[0], out.r2.b[3], out.l2.b[0], out.l2.b[3],
                 out.motorLeft, out.motorRight, out.lightName);
        }

        if (out.light.managed && lastLightName != out.lightName) {
            lastLightName = out.lightName;
            if (out.light.on)
                logf("lightbar: %s (%d,%d,%d) brightness %d", out.lightName, out.light.r, out.light.g, out.light.b,
                     out.light.brightness);
            else
                logf("lightbar: reset to DSX profile");
        }

        // Send on change, plus a keep-alive every second (DSX drops mod
        // changes 60 s after the last valid packet). Trigger and rumble
        // changes may go every 20 ms; the lightbar colour changes at most
        // every 33 ms (30 Hz) so the RPM gradient stays smooth.
        const ULONGLONG kLightMinMs = 33;
        bool hardChanged = out.r2 != curR2 || out.l2 != curL2 || out.motorLeft != curML || out.motorRight != curMR;
        bool lightChanged = out.light != curLight;
        bool due = !sentOnce || now - lastSend > 1000;
        bool hardDue = hardChanged && now - lastSend >= 20;
        bool lightDue = lightChanged && now - lastLightSend >= kLightMinMs;
        if (g_queue && (due || hardDue || lightDue)) {
            bool takeLight = due || !lightChanged || lightDue;
            const Light& sentLight = takeLight ? out.light : curLight;
            bool resetLight = takeLight && lightChanged && out.light.managed && !out.light.on;
            sendState(out.r2, out.l2, g_cfg.rumble != 0, out.motorLeft, out.motorRight, sentLight, resetLight);
            if (!sentOnce) logf("first DSX packet sent");
            curR2 = out.r2;
            curL2 = out.l2;
            curML = out.motorLeft;
            curMR = out.motorRight;
            if (takeLight) {
                curLight = out.light;
                lastLightSend = now;
            }
            lastSend = now;
            sentOnce = true;
        }
        Sleep(sleepMs);
    }
}

bool g_started = false;

void start() {
    if (g_started) return;
    g_started = true;
    wchar_t logPath[MAX_PATH];
    swprintf(logPath, MAX_PATH, L"%lsNFSHeatDualSenseTriggers.log", g_dir);
    g_log = _wfopen(logPath, L"w");
    HANDLE th = CreateThread(nullptr, 0, worker, nullptr, 0, nullptr);
    if (th) CloseHandle(th);
}

}  // namespace

extern "C" __declspec(dllexport) void InitializeASI() { start(); }

BOOL WINAPI DllMain(HINSTANCE inst, DWORD reason, LPVOID) {
    if (reason == DLL_PROCESS_ATTACH) {
        DisableThreadLibraryCalls(inst);
        GetModuleFileNameW(inst, g_dir, MAX_PATH);
        wchar_t* slash = wcsrchr(g_dir, L'\\');
        if (slash) slash[1] = 0;
    }
    return TRUE;
}
