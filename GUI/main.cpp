// Emberflux — system audio visualizer (glowing layered "waveform ribbon")
//
// A fan of hairlines tapering to points at both ends. The body of the ribbon
// is shaped by the live spectrum of your desktop audio: bass in the middle,
// treble toward the tips. STEREO: the left half of the ribbon is driven
// by the left channel, the right half by the right channel. Lines are drawn additively with per-vertex heat
// colours, bloomed through a blur pass, with embers thrown off on beats.
//
// Build: ./build.sh
// Run:   ./emberflux [pulse-source-name]
//
// Keys:  SPACE / C  next palette      F  fullscreen
//        H          hide/show HUD     S  save screenshot
//        Esc        unfocus terminal, or quit if it isn't focused
//        Click the terminal panel to type into it.
//
// Dashboard overlay (drawn on top of the ribbon, same window):
//   top-left  network / IPs      top-right  clock / date / location
//   bottom-left  CPU / RAM / GPU / disk      bottom-right  real shell (libvterm)
//
// Options:  --demo        built-in fake music (no audio needed)
//           --palette N   start on palette 0-4 (Ember Aurora Nebula Glacier Ink)
//           --fullscreen  start fullscreen
//           --msaa        4x MSAA on the window (heavier; barely visible)
//           --font PATH   monospace TTF for HUD + terminal (auto-detected by default)
//           --location S  text shown under the clock (or set DASH_LOCATION)

#include "raylib.h"
#include "rlgl.h"
#include <pulse/simple.h>
#include <pulse/error.h>
#include <atomic>
#include <thread>
#include <mutex>
#include <complex>
#include <vector>
#include <string>
#include <cmath>
#include <cstring>
#include <cstdio>
#include <cstdlib>
#include <cstdint>
#include <algorithm>

#include "stats.h"
#include "terminal.h"

// ============================================================
// Config
static const int   SCREEN_W  = 1200;
static const int   SCREEN_H  = 600;
static const int   NUM_LINES = 72;      // hairlines forming the ribbon
static const int   NUM_PTS   = 480;     // samples per hairline
static const int   HIST      = 8;       // short spectrum history (frames)
static const int   NB        = 120;     // log-spaced spectrum bands
static const int   FFT_N     = 4096;    // ~10.8 Hz/bin -> proper bass detail
static const int   HOP       = 512;     // ~11.6 ms between spectra
static const float RATE      = 44100.0f;
static const float F_LO      = 28.0f;
static const float F_HI      = 16000.0f;
static const float DB_RANGE  = 50.0f;   // dynamic range shown
static const int   MAX_PART  = 1400;

static inline float bandFreq(float b) { return F_LO * powf(F_HI / F_LO, b / (float)NB); }

// ============================================================
// Audio capture + FFT on a background thread
struct AudioCapture {
    pa_simple* s = nullptr;
    std::string current_source;
    std::thread th;
    std::atomic<bool> running{false};
    std::mutex mtx;

    // Shared with the render thread (guarded by mtx)
    float dbPeak[2][NB];    // [0]=left [1]=right: max level since the last read (never miss a transient)
    float dbLast[2][NB];    // latest spectrum per channel
    float fluxAcc = 0;      // strongest onset energy since last read
    float bassFluxAcc = 0;

    AudioCapture() { for (int c = 0; c < 2; c++) for (int i = 0; i < NB; i++) dbPeak[c][i] = dbLast[c][i] = -120.0f; }

    static std::string query_default_sink() {
        std::string out;
        FILE* p = popen("pactl get-default-sink 2>/dev/null", "r");
        if (!p) return out;
        char buf[256];
        if (fgets(buf, sizeof(buf), p)) out = buf;
        pclose(p);
        while (!out.empty() && (out.back()=='\n' || out.back()=='\r' || out.back()==' '))
            out.pop_back();
        return out;
    }

    pa_simple* open(const std::string& src, int& err) {
        pa_sample_spec ss{};
        ss.format   = PA_SAMPLE_FLOAT32LE;
        ss.rate     = (uint32_t)RATE;
        ss.channels = 2;                       // interleaved L,R
        pa_buffer_attr attr{};
        attr.maxlength = (uint32_t)-1;
        attr.tlength   = (uint32_t)-1;
        attr.prebuf    = (uint32_t)-1;
        attr.minreq    = (uint32_t)-1;
        attr.fragsize  = (uint32_t)(HOP * 2 * sizeof(float));
        return pa_simple_new(nullptr, "Emberflux", PA_STREAM_RECORD,
                             src.empty() ? nullptr : src.c_str(),
                             "desktop audio", &ss, nullptr, &attr, &err);
    }

    bool init(const std::string& requested = "") {
        int err = 0;
        std::string src = requested;
        if (src.empty()) {
            const char* env = getenv("PULSE_SOURCE");
            if (env && *env) {
                src = env;
            } else {
                std::string sink = query_default_sink();
                src = sink.empty() ? "@DEFAULT_MONITOR@" : sink + ".monitor";
            }
        }
        s = open(src, err);
        if (!s && src != "@DEFAULT_MONITOR@") {
            TraceLog(LOG_WARNING, "Audio: '%s' failed (%s), trying @DEFAULT_MONITOR@",
                     src.c_str(), pa_strerror(err));
            src = "@DEFAULT_MONITOR@";
            s = open(src, err);
        }
        if (!s) {
            TraceLog(LOG_WARNING, "Audio: could not open '%s': %s", src.c_str(), pa_strerror(err));
            return false;
        }
        current_source = src;
        TraceLog(LOG_INFO, "Audio capture started on: %s", src.c_str());
        running = true;
        th = std::thread(&AudioCapture::loop, this);
        return true;
    }

    // Radix-2 FFT with a precomputed twiddle table (no accumulated phase error).
    static void fft(std::vector<std::complex<float>>& a, const std::vector<std::complex<float>>& tw) {
        int n = (int)a.size();
        for (int i = 1, j = 0; i < n; i++) {
            int bit = n >> 1;
            for (; j & bit; bit >>= 1) j ^= bit;
            j ^= bit;
            if (i < j) std::swap(a[i], a[j]);
        }
        for (int len = 2; len <= n; len <<= 1) {
            int half = len / 2, step = n / len;
            for (int i = 0; i < n; i += len) {
                for (int j = 0; j < half; j++) {
                    const std::complex<float> w = tw[j * step], b = a[i + j + half];
                    const float vr = b.real() * w.real() - b.imag() * w.imag();
                    const float vi = b.real() * w.imag() + b.imag() * w.real();
                    const std::complex<float> u = a[i + j];
                    a[i + j]        = { u.real() + vr, u.imag() + vi };
                    a[i + j + half] = { u.real() - vr, u.imag() - vi };
                }
            }
        }
    }

    void loop() {
        std::vector<float> win[2] = { std::vector<float>(FFT_N, 0.0f), std::vector<float>(FFT_N, 0.0f) };
        std::vector<float> hann(FFT_N);
        double hsum = 0;
        for (int i = 0; i < FFT_N; i++) {
            hann[i] = 0.5f - 0.5f * cosf(2.0f * (float)M_PI * i / (FFT_N - 1));
            hsum += hann[i];
        }
        const float norm = (float)(2.0 / hsum);   // full-scale sine -> magnitude 1.0
        std::vector<std::complex<float>> tw(FFT_N / 2), buf(FFT_N);
        for (int i = 0; i < FFT_N / 2; i++) {
            double ang = -2.0 * M_PI * i / FFT_N;
            tw[i] = { (float)cos(ang), (float)sin(ang) };
        }
        std::vector<float> mag[2] = { std::vector<float>(FFT_N / 2 + 2, 0.0f), std::vector<float>(FFT_N / 2 + 2, 0.0f) };
        std::vector<float> tmp(HOP * 2);
        const float binHz = RATE / FFT_N;

        // per-band constants
        int   kLo[NB], kHi[NB];
        float kc[NB], tilt[NB];
        bool  narrow[NB], isBass[NB];
        for (int b = 0; b < NB; b++) {
            float f0 = bandFreq((float)b), f1 = bandFreq(b + 1.0f), fc = sqrtf(f0 * f1);
            float k0 = f0 / binHz, k1 = f1 / binHz;
            narrow[b] = (k1 - k0) < 1.5f;
            kc[b]  = fc / binHz;
            kLo[b] = std::max(1, (int)ceilf(k0));
            kHi[b] = std::min(FFT_N / 2, std::max(kLo[b], (int)floorf(k1)));
            // Music falls ~3.5 dB/oct; tilt so every octave gets a fair say.
            tilt[b] = 3.5f * log2f(fc / 250.0f);
            isBass[b] = fc < 180.0f;
        }
        float prev[2][NB];
        for (int c = 0; c < 2; c++) for (int b = 0; b < NB; b++) prev[c][b] = -90.0f;

        // FFT + band analysis for one channel's window
        auto analyze = [&](int ch, float* nb, float& flux, float& bflux) {
            const std::vector<float>& m = mag[ch];     // magnitudes already computed for this channel

            flux = 0; bflux = 0; int nbass = 0;
            for (int b = 0; b < NB; b++) {
                float v;
                if (narrow[b]) {
                    int ki = (int)kc[b]; float fr = kc[b] - ki;
                    v = m[ki] * (1 - fr) + m[std::min(ki + 1, FFT_N / 2)] * fr;
                } else {
                    float mx = 0, p2 = 0; int cnt = 0;
                    for (int k = kLo[b]; k <= kHi[b]; k++) {
                        mx = std::max(mx, m[k]); p2 += m[k] * m[k]; cnt++;
                    }
                    float rms = cnt ? sqrtf(p2 / cnt) : 0.0f;
                    v = 0.7f * mx + 0.3f * rms;   // peaks for tonal, energy for noisy
                }
                float db = 20.0f * log10f(v + 1e-7f) + tilt[b];
                nb[b] = std::max(db, -120.0f);
                float d = std::max(nb[b], -90.0f) - prev[ch][b];
                if (d > 0) { flux += d; if (isBass[b]) bflux += d; }
                if (isBass[b]) nbass++;
                prev[ch][b] = std::max(nb[b], -90.0f);
            }
            flux /= NB; bflux /= std::max(1, nbass);
        };

        while (running) {
            int err;
            if (pa_simple_read(s, tmp.data(), HOP * 2 * sizeof(float), &err) < 0) break;

            // slide each channel's window and append the de-interleaved new samples
            for (int ch = 0; ch < 2; ch++) {
                std::memmove(win[ch].data(), win[ch].data() + HOP, (FFT_N - HOP) * sizeof(float));
                float* dst = win[ch].data() + (FFT_N - HOP);
                for (int i = 0; i < HOP; i++) dst[i] = tmp[i * 2 + ch];
            }

            // Pack L into the real part and R into the imaginary part of one complex FFT,
            // then separate them: X_L = (Z[k] + conj Z[N-k]) / 2, X_R = (Z[k] - conj Z[N-k]) / 2i.
            // Exactly the same spectra as two FFTs, for half the work.
            for (int i = 0; i < FFT_N; i++) buf[i] = { win[0][i] * hann[i], win[1][i] * hann[i] };
            fft(buf, tw);
            for (int k = 0; k <= FFT_N / 2; k++) {
                const std::complex<float> z = buf[k], zc = std::conj(buf[(FFT_N - k) & (FFT_N - 1)]);
                const float lr = z.real() + zc.real(), li = z.imag() + zc.imag();
                const float rr = z.real() - zc.real(), ri = z.imag() - zc.imag();
                mag[0][k] = 0.5f * norm * sqrtf(lr * lr + li * li);
                mag[1][k] = 0.5f * norm * sqrtf(rr * rr + ri * ri);
            }

            float nb[2][NB], fl[2], bfl[2];
            for (int ch = 0; ch < 2; ch++) analyze(ch, nb[ch], fl[ch], bfl[ch]);
            float flux  = std::max(fl[0],  fl[1]);     // an onset in either channel counts
            float bflux = std::max(bfl[0], bfl[1]);

            std::lock_guard<std::mutex> lk(mtx);
            for (int ch = 0; ch < 2; ch++)
                for (int b = 0; b < NB; b++) {
                    dbLast[ch][b] = nb[ch][b];
                    dbPeak[ch][b] = std::max(dbPeak[ch][b], nb[ch][b]);
                }
            fluxAcc     = std::max(fluxAcc, flux);
            bassFluxAcc = std::max(bassFluxAcc, bflux);
        }
    }

    void close() {
        running = false;
        if (th.joinable()) th.join();
        if (s) { pa_simple_free(s); s = nullptr; }
    }
};

// ============================================================
// Palettes
struct Palette {
    const char* name;
    bool   light;
    Vector3 stops[5];       // cold -> white-hot
    Color  bgTop, bgBot;
    Vector3 glow;           // centre glow tint
};

static const Palette PALETTES[] = {
    { "Ember", false,
      {{0.28f,0.02f,0.07f},{0.88f,0.13f,0.12f},{1.00f,0.49f,0.08f},{1.00f,0.82f,0.36f},{1.00f,0.97f,0.86f}},
      {12, 7, 14, 255}, {3, 2, 5, 255}, {0.95f, 0.30f, 0.12f} },
    { "Aurora", false,
      {{0.03f,0.13f,0.34f},{0.05f,0.56f,0.58f},{0.20f,0.95f,0.60f},{0.62f,1.00f,0.86f},{0.95f,1.00f,1.00f}},
      {3, 10, 18, 255}, {2, 3, 7, 255}, {0.10f, 0.70f, 0.55f} },
    { "Nebula", false,
      {{0.20f,0.05f,0.48f},{0.56f,0.12f,0.82f},{0.96f,0.26f,0.66f},{1.00f,0.62f,0.56f},{1.00f,0.93f,0.91f}},
      {10, 4, 20, 255}, {3, 2, 8, 255}, {0.55f, 0.15f, 0.85f} },
    { "Glacier", false,
      {{0.10f,0.18f,0.48f},{0.25f,0.52f,0.96f},{0.55f,0.82f,1.00f},{0.86f,0.96f,1.00f},{1.00f,1.00f,1.00f}},
      {5, 9, 18, 255}, {2, 4, 9, 255}, {0.25f, 0.50f, 0.95f} },
    { "Ink", true,
      {{0.04f,0.04f,0.05f},{0.10f,0.10f,0.12f},{0.16f,0.16f,0.19f},{0.22f,0.22f,0.26f},{0.30f,0.30f,0.34f}},
      {255, 255, 255, 255}, {246, 245, 242, 255}, {0, 0, 0} },
};
static const int NUM_PAL = (int)(sizeof(PALETTES) / sizeof(PALETTES[0]));

static inline float clamp01(float x) { return std::clamp(x, 0.0f, 1.0f); }
static inline float lerpf(float a, float b, float t) { return a + (b - a) * t; }

static Vector3 palAt(const Palette& p, float t) {
    t = clamp01(t) * 4.0f;
    int i = std::min((int)t, 3);
    float r = t - i; r = r * r * (3 - 2 * r);
    return { lerpf(p.stops[i].x, p.stops[i + 1].x, r),
             lerpf(p.stops[i].y, p.stops[i + 1].y, r),
             lerpf(p.stops[i].z, p.stops[i + 1].z, r) };
}
static inline Color toColor(Vector3 c, float a) {
    return Color{ (unsigned char)(clamp01(c.x) * 255), (unsigned char)(clamp01(c.y) * 255),
                  (unsigned char)(clamp01(c.z) * 255), (unsigned char)(clamp01(a) * 255) };
}

// ============================================================
static uint32_t rngState = 0x9E3779B9u;
static inline float rnd() {                         // 0..1
    rngState ^= rngState << 13; rngState ^= rngState >> 17; rngState ^= rngState << 5;
    return (rngState & 0xFFFFFF) / 16777216.0f;
}
static inline float rndr(float a, float b) { return a + (b - a) * rnd(); }

static float sampleBands(const float* f, float pos) {
    pos = std::clamp(pos, 0.0f, (float)(NB - 1));
    int i = (int)pos;
    float fr = pos - i;
    return f[i] * (1 - fr) + f[std::min(i + 1, NB - 1)] * fr;
}

struct Particle { float x, y, vx, vy, life, maxLife, size, heat, dir; };

// Fake stereo music so the window is alive without audio (and for --demo).
// Kick is centred, the lead pans around, a second tone pans the opposite way,
// and the hats ping-pong left/right.
static void demoSpectrum(float t, float db[2][NB], float& flux, float& bflux) {
    float beat = fmodf(t, 0.5f);
    float kick = expf(-beat * 9.0f);
    float hatL = expf(-fmodf(t + 0.25f, 1.0f) * 20.0f);
    float hatR = expf(-fmodf(t + 0.75f, 1.0f) * 20.0f);
    float lead = 0.5f + 0.5f * sinf(t * 0.9f);
    float pan  = sinf(t * 0.7f);                              // -1 = left, +1 = right
    float gL = 0.15f + 0.85f * (0.5f - 0.5f * pan), gR = 0.15f + 0.85f * (0.5f + 0.5f * pan);
    static float prevKick = 0;
    for (int b = 0; b < NB; b++) {
        float x = b / (float)NB;
        float bassHit = 62.0f * kick * expf(-x * x * 55.0f);
        float leadV   = 26.0f * expf(-powf((x - (0.30f + 0.35f * lead)) * 9.0f, 2.0f));
        float padV    = 18.0f * expf(-powf((x - 0.12f - 0.05f * sinf(t * 2.1f)) * 14.0f, 2.0f));
        float hatMask = clamp01((x - 0.55f) * 3.0f);
        for (int ch = 0; ch < 2; ch++) {
            float gLead = ch == 0 ? gL : gR, gPad = ch == 0 ? gR : gL;
            float hat = ch == 0 ? hatL : hatR;
            float v = -78.0f + 14.0f * sinf(t * 1.3f + b * 0.2f + ch * 1.7f) * 0.3f;
            v += bassHit + leadV * gLead + padV * gPad + 34.0f * hat * hatMask;
            db[ch][b] = v - 28.0f * x * 0.3f;
        }
    }
    bflux = std::max(0.0f, kick - prevKick) * 30.0f;
    flux  = bflux * 0.5f + std::max(hatL, hatR) * 2.0f;
    prevKick = kick;
}

// ============================================================
// Dashboard helpers (HUD text formatting + monospace font lookup)
static std::string fmt_kbps(double kbps) {
    char buf[64];
    if (kbps >= 1024.0) std::snprintf(buf, sizeof(buf), "%.1f Mb/s", kbps / 1024.0);
    else std::snprintf(buf, sizeof(buf), "%.0f Kb/s", kbps);
    return buf;
}
static std::string fmt_gb(double used, double total) {
    char buf[64];
    std::snprintf(buf, sizeof(buf), "%.1f / %.1f GB", used, total);
    return buf;
}
static std::string fmt_pct(double pct) {
    if (pct < 0) return "n/a";
    char buf[32];
    std::snprintf(buf, sizeof(buf), "%.0f%%", pct);
    return buf;
}

static bool file_readable(const std::string& path) {
    FILE* f = fopen(path.c_str(), "rb");
    if (f) { fclose(f); return true; }
    return false;
}

static std::string find_monospace_font() {
    if (std::system("command -v fc-match >/dev/null 2>&1") == 0) {
        FILE* p = popen("fc-match -f '%{file}' monospace 2>/dev/null", "r");
        if (p) {
            char buf[1024] = {0};
            size_t n = fread(buf, 1, sizeof(buf) - 1, p);
            pclose(p);
            std::string path(buf, n);
            while (!path.empty() && (path.back() == '\n' || path.back() == '\r' || path.back() == ' ')) path.pop_back();
            if (!path.empty() && file_readable(path)) return path;
        }
    }
    static const char* candidates[] = {
        "/usr/share/fonts/TTF/DejaVuSansMono.ttf",               // Arch
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        "/usr/share/fonts/dejavu/DejaVuSansMono.ttf",
        "/usr/share/fonts/liberation/LiberationMono-Regular.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
        "/usr/share/fonts/noto/NotoSansMono-Regular.ttf",
        "/usr/share/fonts/truetype/noto/NotoSansMono-Regular.ttf",
    };
    for (const char* p : candidates) if (file_readable(p)) return p;
    return std::string();
}

// Panel frame in the visualizer's style: dark palette-tinted fill, a crisp
// bright border, and soft additive glow layers outside and inside it.
static void drawGlowPanel(Rectangle r, Color accent, Color bright, Color fill,
                          float glow, bool light) {
    DrawRectangleRec(r, fill);
    if (light) {                                   // "Ink" palette: no glow on white
        DrawRectangleLinesEx(r, 1.5f, Color{accent.r, accent.g, accent.b, 210});
        return;
    }
    BeginBlendMode(BLEND_ADDITIVE);
    for (int i = 1; i <= 7; i++) {                 // outer halo, fading with distance
        float sp = i * 2.4f;
        float a = std::clamp(glow * 0.20f / (0.6f + i * 0.55f), 0.0f, 1.0f);
        DrawRectangleLinesEx(Rectangle{ r.x - sp, r.y - sp, r.width + 2 * sp, r.height + 2 * sp },
                             2.6f, Color{accent.r, accent.g, accent.b, (unsigned char)(a * 255)});
    }
    for (int i = 0; i < 4; i++) {                  // inner glow, fading inward
        float in = 1.5f + i * 2.2f;
        float a = std::clamp(glow * 0.16f / (1.0f + i), 0.0f, 1.0f);
        DrawRectangleLinesEx(Rectangle{ r.x + in, r.y + in, r.width - 2 * in, r.height - 2 * in },
                             2.2f, Color{accent.r, accent.g, accent.b, (unsigned char)(a * 255)});
    }
    EndBlendMode();
    DrawRectangleLinesEx(r, 1.5f, Color{bright.r, bright.g, bright.b, 235});
}

// Terminal panel: bottom-right, sized as a fraction of the window with a floor.
static const float HUD_PAD     = 28.0f;
static const float HUD_PANEL_W = 350.0f;
static void terminalRect(int W, int H, float& x, float& y, float& w, float& h) {
    w = std::max(360.0f, W * 0.32f);
    h = std::max(240.0f, H * 0.34f);
    x = W - HUD_PAD - w;
    y = H - HUD_PAD - h;
}

// ============================================================
int main(int argc, char** argv) {
    bool demo = false;
    int  shotFrames = -1, startPal = 0;
    std::string reqSrc, fontPath;
    bool startFullscreen = false, useMsaa = false;
    std::string location;
    if (const char* e = getenv("DASH_LOCATION")) location = e;
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--demo")) demo = true;
        else if (!strcmp(argv[i], "--fullscreen")) startFullscreen = true;
        else if (!strcmp(argv[i], "--msaa")) useMsaa = true;
        else if (!strcmp(argv[i], "--font") && i + 1 < argc) fontPath = argv[++i];
        else if (!strcmp(argv[i], "--location") && i + 1 < argc) location = argv[++i];
        else if (!strcmp(argv[i], "--palette") && i + 1 < argc) startPal = atoi(argv[++i]) % 5;
        else if (!strcmp(argv[i], "--shot") && i + 1 < argc) shotFrames = atoi(argv[++i]);
        else reqSrc = argv[i];
    }

    // The ribbon is drawn into an offscreen buffer, so MSAA on the window itself
    // buys almost nothing and costs a lot at fullscreen: opt-in with --msaa.
    SetConfigFlags((useMsaa ? FLAG_MSAA_4X_HINT : 0) | FLAG_WINDOW_RESIZABLE | FLAG_VSYNC_HINT);
    InitWindow(SCREEN_W, SCREEN_H, "Emberflux — System Audio Visualizer");
    SetTargetFPS(60);
    SetExitKey(KEY_NULL);                       // Esc is handled below (unfocus terminal, else quit)
    if (startFullscreen) ToggleFullscreen();

    // ---- dashboard: fonts, stats thread, embedded terminal
    if (fontPath.empty() || !file_readable(fontPath)) {
        if (!fontPath.empty()) fprintf(stderr, "--font '%s' not readable, auto-detecting.\n", fontPath.c_str());
        fontPath = find_monospace_font();
    }
    Font fSmall = GetFontDefault(), fBody = GetFontDefault(), fClock = GetFontDefault();
    const float SZ_SMALL = 14.0f, SZ_BODY = 16.0f, SZ_CLOCK = 40.0f;
    bool ownFonts = false;
    if (!fontPath.empty()) {
        fSmall = LoadFontEx(fontPath.c_str(), (int)SZ_SMALL, nullptr, 0);
        fBody  = LoadFontEx(fontPath.c_str(), (int)SZ_BODY,  nullptr, 0);
        fClock = LoadFontEx(fontPath.c_str(), (int)SZ_CLOCK, nullptr, 0);
        for (Font* f : { &fSmall, &fBody, &fClock }) SetTextureFilter(f->texture, TEXTURE_FILTER_BILINEAR);
        ownFonts = true;
    } else {
        fprintf(stderr, "No monospace font found - using raylib's default font, terminal disabled.\n"
                        "Install one (e.g. ttf-dejavu) or pass --font PATH.\n");
    }

    StatsCollector stats;
    stats.start(location);

    EmbeddedTerminal terminal;
    bool terminalOk = false;
    float shellRestartCool = 0.0f;
    if (!fontPath.empty()) {
        float tx, ty, tw, th;
        terminalRect(GetScreenWidth(), GetScreenHeight(), tx, ty, tw, th);
        terminalOk = terminal.init(fontPath.c_str(), (int)tw, (int)th, 15.0f);
        if (terminalOk) terminal.set_panel(tx, ty, tw, th);
        else fprintf(stderr, "terminal: failed to start - panel disabled.\n");
    }

    AudioCapture audio;
    bool audioOk = !demo && audio.init(reqSrc);

    // ---- bloom resources
    const char* blurFs =
        "#version 330\n"
        "in vec2 fragTexCoord; in vec4 fragColor;\n"
        "uniform sampler2D texture0; uniform vec2 dir;\n"
        "out vec4 finalColor;\n"
        "void main(){\n"
        "  vec3 c = texture(texture0, fragTexCoord).rgb * 0.2270270270;\n"
        "  c += texture(texture0, fragTexCoord + dir*1.3846153846).rgb * 0.3162162162;\n"
        "  c += texture(texture0, fragTexCoord - dir*1.3846153846).rgb * 0.3162162162;\n"
        "  c += texture(texture0, fragTexCoord + dir*3.2307692308).rgb * 0.0702702703;\n"
        "  c += texture(texture0, fragTexCoord - dir*3.2307692308).rgb * 0.0702702703;\n"
        "  finalColor = vec4(c, 1.0);\n"
        "}\n";
    Shader blur = LoadShaderFromMemory(nullptr, blurFs);
    bool haveBlur = IsShaderValid(blur);
    int  dirLoc = haveBlur ? GetShaderLocation(blur, "dir") : -1;

    // soft radial glow sprite for the background
    Image gi = GenImageGradientRadial(256, 256, 0.0f, WHITE, BLACK);
    Texture2D glowTex = LoadTextureFromImage(gi);
    UnloadImage(gi);
    SetTextureFilter(glowTex, TEXTURE_FILTER_BILINEAR);

    RenderTexture2D rtScene{}, rtA{}, rtA2{}, rtB{}, rtB2{};
    int rtW = 0, rtH = 0;
    auto buildRTs = [&](int w, int h) {
        if (rtScene.id) { UnloadRenderTexture(rtScene); UnloadRenderTexture(rtA); UnloadRenderTexture(rtA2);
                          UnloadRenderTexture(rtB);     UnloadRenderTexture(rtB2); }
        w = std::max(w, 64); h = std::max(h, 64);
        rtScene = LoadRenderTexture(w, h);
        rtA  = LoadRenderTexture(std::max(w / 3, 8), std::max(h / 3, 8));
        rtA2 = LoadRenderTexture(std::max(w / 3, 8), std::max(h / 3, 8));
        rtB  = LoadRenderTexture(std::max(w / 8, 8), std::max(h / 8, 8));
        rtB2 = LoadRenderTexture(std::max(w / 8, 8), std::max(h / 8, 8));
        for (auto* r : { &rtScene, &rtA, &rtA2, &rtB, &rtB2 }) {
            SetTextureFilter(r->texture, TEXTURE_FILTER_BILINEAR);
            SetTextureWrap(r->texture, TEXTURE_WRAP_CLAMP);
        }
        rtW = w; rtH = h;
    };
    buildRTs(GetScreenWidth(), GetScreenHeight());

    auto blurPass = [&](RenderTexture2D& src, RenderTexture2D& dst, float dx, float dy) {
        float d[2] = { dx / src.texture.width, dy / src.texture.height };
        if (haveBlur) SetShaderValue(blur, dirLoc, d, SHADER_UNIFORM_VEC2);
        BeginTextureMode(dst);
        ClearBackground(BLACK);
        if (haveBlur) BeginShaderMode(blur);
        DrawTextureRec(src.texture, Rectangle{0, 0, (float)src.texture.width, -(float)src.texture.height},
                       Vector2{0, 0}, WHITE);
        if (haveBlur) EndShaderMode();
        EndTextureMode();
    };
    auto downscale = [&](RenderTexture2D& src, RenderTexture2D& dst) {
        BeginTextureMode(dst);
        ClearBackground(BLACK);
        DrawTexturePro(src.texture,
                       Rectangle{0, 0, (float)src.texture.width, -(float)src.texture.height},
                       Rectangle{0, 0, (float)dst.texture.width, (float)dst.texture.height},
                       Vector2{0, 0}, 0.0f, WHITE);
        EndTextureMode();
    };

    // ---- per-point constants (don't depend on time or line)
    static float ptX[NUM_PTS], ptAx[NUM_PTS], ptBp[NUM_PTS], ptEnv[NUM_PTS], ptW[NUM_PTS];
    // Per-point tables so the per-line inner loop has no sinf/sqrtf/band-index math:
    // sin(A+B) = sinA*cosB + cosA*sinB with A (per point) precomputed once.
    static float ptS9[NUM_PTS], ptC9[NUM_PTS], ptS17[NUM_PTS], ptC17[NUM_PTS], ptS5[NUM_PTS], ptC5[NUM_PTS];
    static float ptSqEnv[NUM_PTS], ptBf[NUM_PTS];
    static int   ptB0[NUM_PTS], ptB1[NUM_PTS];
    for (int p = 0; p < NUM_PTS; p++) {
        float x = (p / (float)(NUM_PTS - 1)) * 2.0f - 1.0f, ax = fabsf(x);
        ptX[p] = x; ptAx[p] = ax;
        ptBp[p] = powf(ax, 0.85f) * (NB - 1);                  // bass centre, treble at the tips
        { float bp = std::clamp(ptBp[p], 0.0f, (float)(NB - 1)); int i = (int)bp;
          ptB0[p] = i; ptB1[p] = std::min(i + 1, NB - 1); ptBf[p] = bp - i; }
        ptS9[p]  = sinf(x * 9.0f);  ptC9[p]  = cosf(x * 9.0f);
        ptS17[p] = sinf(x * 17.0f); ptC17[p] = cosf(x * 17.0f);
        ptS5[p]  = sinf(x * 5.0f);  ptC5[p]  = cosf(x * 5.0f);
        ptEnv[p] = powf(std::max(0.0f, 1.0f - powf(ax, 2.3f)), 1.3f);   // spindle envelope
        // stereo weight: 0 = pure left channel (x<0), 1 = pure right channel (x>0),
        // with a short smooth crossfade through the centre so there is no seam.
        const float CF = 0.10f;
        float tw = clamp01((x + CF) / (2.0f * CF));
        ptW[p] = tw * tw * (3.0f - 2.0f * tw);
        ptSqEnv[p] = sqrtf(ptEnv[p]);
    }

    // ---- state
    static float histSharp[2][HIST][NB]{}, histSoft[2][HIST][NB]{};
    int   head = 0;
    float smooth[2][NB]{};
    float top = -42.0f;            // adaptive ceiling (dB)
    float level = 0, kick = 0, flash = 0, time = 0;
    float fluxAvg = 1.0f, beatCool = 0, quietT = 0;
    int   curFps = 60;
    int   pal = startPal;
    float hudT = 6.0f;             // seconds the HUD stays visible
    bool  hud = true;
    int   frame = 0;
    float topY[NUM_PTS], botY[NUM_PTS], amp[NUM_PTS];
    for (int p = 0; p < NUM_PTS; p++) topY[p] = botY[p] = 0, amp[p] = 0;
    std::vector<Particle> parts; parts.reserve(MAX_PART);
    std::vector<Vector2> crestTop(NUM_PTS), crestBot(NUM_PTS);
    float labelFreqs[] = { 50, 100, 250, 500, 1000, 2000, 5000, 10000 };

    while (!WindowShouldClose()) {
        float dt = std::min(GetFrameTime(), 0.05f);
        time += dt;
        frame++;

        // ---- input routing: click the terminal to type in it; Esc unfocuses, then quits
        if (terminalOk && hud && IsMouseButtonPressed(MOUSE_BUTTON_LEFT)) {
            Vector2 m = GetMousePosition();
            terminal.set_focused(terminal.contains(m.x, m.y));
        }
        if (!hud && terminalOk) terminal.set_focused(false);
        if (IsKeyPressed(KEY_ESCAPE)) {
            if (terminalOk && terminal.focused()) terminal.set_focused(false);
            else break;
        }
        if (terminalOk && terminal.focused()) {
            terminal.handle_input();                // all other keys go to the shell
        } else {
            if (IsKeyPressed(KEY_SPACE) || IsKeyPressed(KEY_C)) { pal = (pal + 1) % NUM_PAL; hudT = 3.0f; }
            if (IsKeyPressed(KEY_H)) hud = !hud;
            if (IsKeyPressed(KEY_F)) ToggleFullscreen();
            if (IsKeyPressed(KEY_S)) TakeScreenshot("emberflux.png");
        }
        if (IsWindowResized()) buildRTs(GetScreenWidth(), GetScreenHeight());
        const Palette& P = PALETTES[pal];

        // ---------------------------------------------------- spectrum in
        float db[2][NB], flux = 0, bflux = 0;
        if (audioOk) {
            std::lock_guard<std::mutex> lk(audio.mtx);
            std::memcpy(db, audio.dbPeak, sizeof(db));
            std::memcpy(audio.dbPeak, audio.dbLast, sizeof(db));
            flux = audio.fluxAcc; bflux = audio.bassFluxAcc;
            audio.fluxAcc = audio.bassFluxAcc = 0;
        } else {
            demoSpectrum(time, db, flux, bflux);
        }

        // auto-gain in the dB domain: instant attack, slow release, absolute floor
        // (one shared ceiling for both channels so left/right balance is preserved)
        float frameMax = -120.0f;
        for (int c = 0; c < 2; c++) for (int b = 0; b < NB; b++) frameMax = std::max(frameMax, db[c][b]);
        top = std::max({ frameMax, top - 2.5f * dt, -42.0f });

        // Idle throttle: after ~3 s of silence (and no embers left) the ribbon is a static
        // line, so drop to 30 fps. Snaps back to 60 the instant sound returns or you type.
        quietT = (frameMax < -62.0f && parts.empty()) ? quietT + dt : 0.0f;
        int wantFps = (quietT > 3.0f && !(terminalOk && terminal.focused())) ? 30 : 60;
        if (wantFps != curFps) { SetTargetFPS(wantFps); curFps = wantFps; }

        float atk = 1.0f - expf(-dt * 48.0f), rel = 1.0f - expf(-dt * 7.0f), sum = 0;
        for (int c = 0; c < 2; c++)
            for (int b = 0; b < NB; b++) {
                float v = powf(clamp01((db[c][b] - (top - DB_RANGE)) / DB_RANGE), 1.35f);
                smooth[c][b] += (v - smooth[c][b]) * (v > smooth[c][b] ? atk : rel);
                sum += smooth[c][b];
            }
        level += (sum / (2 * NB) - level) * (1.0f - expf(-dt * 12.0f));

        // ---------------------------------------------------- beat detection
        float score = flux + 1.5f * bflux;
        beatCool -= dt;
        bool onset = false;
        if (score > fluxAvg * 1.7f + 1.2f && beatCool <= 0 && frameMax > -62.0f) {
            onset = true; beatCool = 0.11f;
            float s = clamp01((score - fluxAvg) / (fluxAvg + 6.0f) * 1.6f);
            kick = std::max(kick, 0.35f + 0.65f * s);
            flash = std::max(flash, kick);
        }
        fluxAvg += (score - fluxAvg) * (1.0f - expf(-dt * 1.6f));
        kick  *= expf(-dt * 7.0f);
        flash *= expf(-dt * 4.0f);

        // ---------------------------------------------------- spatial detail
        // sharp = what the spectrum really is, soft = blurred for body/fill
        head = (head + 1) % HIST;
        for (int c = 0; c < 2; c++) {
            std::memcpy(histSharp[c][head], smooth[c], sizeof(smooth[c]));
            float cur[NB], t2[NB];
            std::memcpy(cur, smooth[c], sizeof(cur));
            for (int pass = 0; pass < 3; pass++) {
                for (int b = 0; b < NB; b++) {
                    float l = cur[std::max(b - 1, 0)], r = cur[std::min(b + 1, NB - 1)];
                    t2[b] = 0.25f * l + 0.5f * cur[b] + 0.25f * r;
                }
                std::memcpy(cur, t2, sizeof(cur));
            }
            std::memcpy(histSoft[c][head], cur, sizeof(cur));
        }

        // ---------------------------------------------------- geometry
        int W = GetScreenWidth(), H = GetScreenHeight();
        float cx = W * 0.5f, cy = H * 0.5f - H * 0.015f;
        float halfW = W * 0.47f;
        float maxAmp = H * 0.40f;

        struct Seg { Vector2 p; Color c; };
        static Seg line[NUM_PTS];

        auto drawRibbon = [&](bool additive) {
            for (int k = 0; k < NUM_LINES; k++) {
                float u  = (k / (float)(NUM_LINES - 1)) * 2.0f - 1.0f;   // -1..1
                float au = fabsf(u);
                int   d  = (int)(au * 3.0f + (u < 0 ? 1 : 0));
                int hi = (head - d + HIST * 4) % HIST;
                const float* fsC[2] = { histSharp[0][hi], histSharp[1][hi] };
                const float* foC[2] = { histSoft [0][hi], histSoft [1][hi] };
                float mixSharp = powf(au, 0.7f);            // outer lines are crisp, inner are soft
                const float b1 = k * 0.35f + time * 0.8f, b2 = -k * 0.21f + time * 1.3f, b3 = k * 0.2f + time;
                const float sb1 = sinf(b1), cb1 = cosf(b1), sb2 = sinf(b2), cb2 = cosf(b2), sb3 = sinf(b3), cb3 = cosf(b3);
                const float wobA = 0.09f + 0.10f * kick, yAmp = 1.5f + 9.0f * level + 6.0f * kick;

                for (int p = 0; p < NUM_PTS; p++) {
                    float x = ptX[p], env = ptEnv[p];
                    // left half <- left channel, right half <- right channel (blended at the centre)
                    const int i0 = ptB0[p], i1 = ptB1[p]; const float bf = ptBf[p];
                    auto chV = [&](int c) {
                        float soft  = foC[c][i0] * (1 - bf) + foC[c][i1] * bf;
                        float sharp = fsC[c][i0] * (1 - bf) + fsC[c][i1] * bf;
                        return lerpf(soft, sharp, mixSharp);
                    };
                    float w  = ptW[p];
                    float v  = (w <= 0.0f) ? chV(0) : (w >= 1.0f) ? chV(1) : lerpf(chV(0), chV(1), w);
                    float h  = 0.03f + 0.97f * v;

                    float wob = 1.0f + wobA * (ptS9[p] * cb1 + ptC9[p] * sb1)
                                     + 0.05f * (ptS17[p] * cb2 + ptC17[p] * sb2);
                    float y = cy - u * env * h * wob * maxAmp;
                    y += env * (ptS5[p] * cb3 + ptC5[p] * sb3) * yAmp;

                    Color c;
                    if (additive) {
                        float heat = clamp01(0.22f + 1.15f * v + 0.18f * kick - 0.38f * au);
                        float a = (0.11f + 0.26f * (1.0f - au)) * (0.35f + 0.65f * ptSqEnv[p])
                                  * (0.75f + 0.5f * flash);
                        c = toColor(palAt(P, heat), a);
                    } else {
                        unsigned char g = (unsigned char)(10 + 55 * au);
                        float a = (0.30f + 0.55f * (1.0f - au)) * (0.25f + 0.75f * ptSqEnv[p]);
                        c = Color{g, g, g, (unsigned char)(a * 255)};
                    }
                    line[p] = { Vector2{ cx + x * halfW, y }, c };
                    if (k == NUM_LINES - 1) { topY[p] = y; amp[p] = v * env; crestTop[p] = line[p].p; }
                    if (k == 0)             { botY[p] = y; crestBot[p] = line[p].p; }
                }
                rlBegin(RL_LINES);
                for (int p = 0; p + 1 < NUM_PTS; p++) {
                    rlCheckRenderBatchLimit(2);
                    rlColor4ub(line[p].c.r, line[p].c.g, line[p].c.b, line[p].c.a);
                    rlVertex2f(line[p].p.x, line[p].p.y);
                    rlColor4ub(line[p + 1].c.r, line[p + 1].c.g, line[p + 1].c.b, line[p + 1].c.a);
                    rlVertex2f(line[p + 1].p.x, line[p + 1].p.y);
                }
                rlEnd();
            }
        };

        // ---------------------------------------------------- embers
        {
            auto spawn = [&](bool burst) {
                if ((int)parts.size() >= MAX_PART) return;
                // pick a point along the ribbon, favouring where it is loud
                int p = (int)rndr(8, NUM_PTS - 8);
                for (int tries = 0; tries < 10; tries++) {
                    int q = (int)rndr(8, NUM_PTS - 8);
                    if (rnd() < amp[q] * 1.4f + 0.02f) { p = q; break; }
                }
                bool up = rnd() < 0.62f;
                Particle e;
                e.x = cx + ptX[p] * halfW + rndr(-3, 3);
                e.y = up ? topY[p] : botY[p];
                float speed = (burst ? rndr(40, 190) : rndr(18, 90)) * (0.6f + level + kick);
                e.dir = up ? -1.0f : 1.0f;
                e.vx = rndr(-30, 30);
                e.vy = e.dir * speed;
                e.maxLife = e.life = rndr(0.9f, 2.6f);
                e.size = rndr(0.7f, 2.0f) * (burst ? 1.3f : 1.0f);
                e.heat = clamp01(0.45f + amp[p] * 0.7f + rndr(-0.1f, 0.2f));
                parts.push_back(e);
            };
            float rate = 10.0f + 260.0f * level * level + 80.0f * level;
            int n = (int)(rate * dt + rnd());
            for (int i = 0; i < n; i++) spawn(false);
            if (onset) { int b = (int)(16 + 90 * kick); for (int i = 0; i < b; i++) spawn(true); }

            for (size_t i = 0; i < parts.size();) {
                Particle& e = parts[i];
                e.life -= dt;
                if (e.life <= 0) { parts[i] = parts.back(); parts.pop_back(); continue; }
                float ph = e.x * 0.013f + e.life * 3.1f;
                e.vx += (sinf(ph) * 70.0f - e.vx * 1.2f) * dt;          // lazy turbulence
                e.vy += e.dir * 28.0f * dt;                              // buoyancy
                e.vy *= (1.0f - 0.55f * dt);
                e.x += e.vx * dt; e.y += e.vy * dt;
                i++;
            }
        }

        // ---------------------------------------------------- draw
        // 1. ribbon + embers into the scene buffer (additive on black)
        if (!P.light) {
            BeginTextureMode(rtScene);
            ClearBackground(BLACK);
            BeginBlendMode(BLEND_ADDITIVE);
            drawRibbon(true);
            // hot crest on the outer edges = the actual live spectrum
            for (int p = 0; p + 1 < NUM_PTS; p++) {
                float env = ptEnv[p];
                float a = (0.30f + 0.5f * flash) * sqrtf(env);
                Color c = toColor(palAt(P, clamp01(0.75f + 0.4f * amp[p])), a);
                DrawLineEx(crestTop[p], crestTop[p + 1], 1.6f, c);
                DrawLineEx(crestBot[p], crestBot[p + 1], 1.6f, toColor(palAt(P, clamp01(0.7f + 0.4f * amp[p])), a * 0.8f));
            }
            for (auto& e : parts) {
                float t = e.life / e.maxLife;
                float tw = 0.6f + 0.4f * sinf(e.x * 0.7f + time * 25.0f + e.y);
                Color c = toColor(palAt(P, e.heat * (0.35f + 0.65f * t)), powf(t, 1.3f) * 0.95f * tw);
                DrawCircleV(Vector2{e.x, e.y}, e.size * (0.5f + 0.5f * t), c);
            }
            EndBlendMode();
            EndTextureMode();

            // 2. bloom chain
            downscale(rtScene, rtA);
            for (int i = 0; i < 2; i++) { blurPass(rtA, rtA2, 1.6f, 0); blurPass(rtA2, rtA, 0, 1.6f); }
            downscale(rtA, rtB);
            for (int i = 0; i < 3; i++) { blurPass(rtB, rtB2, 1.8f, 0); blurPass(rtB2, rtB, 0, 1.8f); }
        }

        if (terminalOk) {
            if (terminal.child_alive()) {
                terminal.pump_pty();
            } else {
                shellRestartCool -= dt;
                if (shellRestartCool <= 0.0f) { terminal.restart_shell(); shellRestartCool = 1.0f; }
            }
        }

        BeginDrawing();
        if (P.light) {
            ClearBackground(P.bgTop);
            DrawRectangleGradientV(0, 0, W, H, P.bgTop, P.bgBot);
            drawRibbon(false);
            for (auto& e : parts) {
                float t = e.life / e.maxLife;
                DrawCircleV(Vector2{e.x, e.y}, e.size * 0.8f, Color{20, 20, 24, (unsigned char)(t * 150)});
            }
        } else {
            DrawRectangleGradientV(0, 0, W, H, P.bgTop, P.bgBot);
            // breathing centre glow
            BeginBlendMode(BLEND_ADD_COLORS);
            float gs = 0.10f + 0.28f * level + 0.30f * flash;
            Color gc = toColor({P.glow.x * gs, P.glow.y * gs, P.glow.z * gs}, 1.0f);
            DrawTexturePro(glowTex, Rectangle{0, 0, 256, 256},
                           Rectangle{cx - W * 0.55f, cy - H * 0.95f, W * 1.1f, H * 1.9f},
                           Vector2{0, 0}, 0.0f, gc);
            // faint horizon
            DrawLineEx(Vector2{cx - halfW, cy}, Vector2{cx + halfW, cy}, 1.0f, Color{36, 36, 40, 255});
            EndBlendMode();

            BeginBlendMode(BLEND_ADD_COLORS);
            Rectangle src{0, 0, (float)rtScene.texture.width, -(float)rtScene.texture.height};
            Rectangle dst{0, 0, (float)W, (float)H};
            DrawTexturePro(rtScene.texture, src, dst, Vector2{0, 0}, 0.0f, WHITE);
            Rectangle srcA{0, 0, (float)rtA.texture.width, -(float)rtA.texture.height};
            Rectangle srcB{0, 0, (float)rtB.texture.width, -(float)rtB.texture.height};
            DrawTexturePro(rtA.texture, srcA, dst, Vector2{0, 0}, 0.0f, WHITE);
            DrawTexturePro(rtA.texture, srcA, dst, Vector2{0, 0}, 0.0f, Color{255, 255, 255, (unsigned char)(80 + 120 * flash)});
            DrawTexturePro(rtB.texture, srcB, dst, Vector2{0, 0}, 0.0f, WHITE);
            DrawTexturePro(rtB.texture, srcB, dst, Vector2{0, 0}, 0.0f, Color{255, 255, 255, (unsigned char)(120 + 120 * flash)});
            EndBlendMode();
        }

        // frequency scale
        if (hud) {
            Color lc = P.light ? Color{0, 0, 0, 70} : Color{255, 255, 255, 60};
            for (float f : labelFreqs) {
                float bpos = NB * logf(f / F_LO) / logf(F_HI / F_LO);
                float ax = powf(clamp01(bpos / (NB - 1)), 1.0f / 0.85f);
                const char* txt = f >= 1000 ? TextFormat("%gk", f / 1000.0f) : TextFormat("%g", f);
                int tw = MeasureText(txt, 10);
                float yy = H - 22.0f;
                for (int sgn = -1; sgn <= 1; sgn += 2) {
                    float xx = cx + sgn * ax * halfW;
                    DrawLineV(Vector2{xx, yy - 6}, Vector2{xx, yy - 2}, lc);
                    DrawText(txt, (int)(xx - tw / 2), (int)yy, 10, lc);
                }
            }
            DrawText("Hz", (int)(cx - 6), (int)(H - 22), 10, lc);

            hudT -= dt;
            float ha = clamp01(hudT / 1.5f);
            if (ha > 0) {
                Color tc = P.light ? Color{0, 0, 0, (unsigned char)(110 * ha)}
                                   : Color{255, 255, 255, (unsigned char)(120 * ha)};
                std::string status = demo ? "demo mode" :
                    audioOk ? audio.current_source : "no system audio - idle demo";
                std::string l1 = status + "   |   palette: " + P.name;
                std::string l2 = "SPACE palette   F fullscreen   S screenshot   H hide   click terminal to type   Esc";
                Color tc2{tc.r, tc.g, tc.b, (unsigned char)(tc.a * 0.7f)};
                Vector2 m1 = MeasureTextEx(fSmall, l1.c_str(), SZ_SMALL, 0);
                Vector2 m2 = MeasureTextEx(fSmall, l2.c_str(), SZ_SMALL, 0);
                DrawTextEx(fSmall, l1.c_str(), Vector2{ cx - m1.x * 0.5f, 12 }, SZ_SMALL, 0, tc);
                DrawTextEx(fSmall, l2.c_str(), Vector2{ cx - m2.x * 0.5f, 32 }, SZ_SMALL, 0, tc2);
            }

            // ---------------- dashboard overlay: stats panels + terminal ----------------
            {
                StatsSnapshot st = stats.get();
                const float pad = HUD_PAD, pw = HUD_PANEL_W, pp = 14.0f;
                const float lineH = SZ_BODY * 1.5f;
                // Colours come from the active palette so the HUD matches the ribbon.
                Vector3 vAcc = palAt(P, clamp01(0.58f + 0.25f * flash));
                Vector3 vBri = palAt(P, 0.92f);
                Color accent = toColor(vAcc, 1.0f), bright = toColor(vBri, 1.0f);
                Color fg  = toColor(palAt(P, 0.97f), 1.0f);
                Color dim = toColor(palAt(P, P.light ? 0.60f : 0.50f), 1.0f);
                Color fillC = P.light ? Color{255, 255, 255, 215}
                                      : Color{P.bgBot.r, P.bgBot.g, P.bgBot.b, 185};
                Color termFill = P.light ? Color{255, 255, 255, 235}
                                         : Color{P.bgBot.r, P.bgBot.g, P.bgBot.b, 225};
                float glow = 0.55f + 0.45f * level + 0.7f * flash;
                auto panel = [&](float x, float y, float w, float h, float g, Color fill) {
                    drawGlowPanel(Rectangle{x, y, w, h}, accent, bright, fill, g, P.light);
                };

                auto text = [&](const Font& f, float sz, const std::string& t, float x, float y, Color c) {
                    DrawTextEx(f, t.c_str(), Vector2{x, y}, sz, 0, c);
                };
                auto textR = [&](const Font& f, float sz, const std::string& t, float xr, float y, Color c) {
                    text(f, sz, t, xr - MeasureTextEx(f, t.c_str(), sz, 0).x, y, c);
                };

                // top-left: network
                {
                    float x = pad, y = pad, h = lineH * 4 + pp * 2;
                    panel(x, y, pw, h, glow, fillC);
                    float tx = x + pp, ty = y + pp;
                    text(fSmall, SZ_SMALL, "NETWORK", tx, ty, dim);                         ty += lineH;
                    text(fBody, SZ_BODY, "DOWN  " + fmt_kbps(st.down_kbps), tx, ty, fg);    ty += lineH;
                    text(fBody, SZ_BODY, "UP    " + fmt_kbps(st.up_kbps),   tx, ty, fg);    ty += lineH;
                    text(fSmall, SZ_SMALL, "V4 " + (st.ipv4.empty() ? std::string("n/a") : st.ipv4), tx, ty, dim);
                }
                // top-right: clock / date / location
                {
                    float x = W - pad - pw, y = pad, h = lineH * 3 + pp * 2 + 14;
                    panel(x, y, pw, h, glow, fillC);
                    float xr = x + pw - pp, ty = y + pp;
                    textR(fClock, SZ_CLOCK, st.time_str, xr, ty, fg);                       ty += SZ_CLOCK * 1.2f;
                    textR(fBody, SZ_BODY, st.date_str, xr, ty, fg);                         ty += lineH;
                    textR(fSmall, SZ_SMALL, st.location.empty() ? std::string("SET DASH_LOCATION") : st.location,
                          xr, ty, dim);
                }
                // bottom-left: system
                {
                    float h = lineH * 5 + pp * 2, x = pad, y = H - pad - h;
                    panel(x, y, pw, h, glow, fillC);
                    float tx = x + pp, ty = y + pp;
                    text(fSmall, SZ_SMALL, "SYSTEM", tx, ty, dim);                           ty += lineH;
                    text(fBody, SZ_BODY, "CPU   " + fmt_pct(st.cpu_pct), tx, ty, fg);        ty += lineH;
                    text(fBody, SZ_BODY, "RAM   " + fmt_gb(st.ram_used_gb, st.ram_total_gb), tx, ty, fg); ty += lineH;
                    std::string gpu = (st.gpu_pct >= 0.0)
                        ? "GPU   " + fmt_pct(st.gpu_pct) + "  VRAM " + fmt_gb(st.vram_used_gb, st.vram_total_gb)
                        : std::string("GPU   n/a");
                    text(fBody, SZ_BODY, gpu, tx, ty, fg);                                   ty += lineH;
                    text(fBody, SZ_BODY, "DISK  " + fmt_gb(st.disk_used_gb, st.disk_total_gb), tx, ty, fg);
                }
                // bottom-right: terminal (respawns if the shell exits)
                if (terminalOk) {
                    float tx, ty, tw, th;
                    terminalRect(W, H, tx, ty, tw, th);
                    terminal.set_panel(tx, ty, tw, th);
                    terminal.resize_panel((int)tw, (int)th);
                    panel(tx, ty, tw, th, terminal.focused() ? glow * 1.25f : glow * 0.6f, termFill);
                    terminal.set_accent(accent);
                    terminal.render();
                }
            }
        }
        EndDrawing();

        if (shotFrames > 0 && frame == shotFrames) { TakeScreenshot("shot.png"); break; }
    }

    audio.close();
    stats.stop();
    terminal.destroy();
    if (ownFonts) { UnloadFont(fSmall); UnloadFont(fBody); UnloadFont(fClock); }
    CloseWindow();
    return 0;
}
