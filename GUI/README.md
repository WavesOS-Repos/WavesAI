// ---------------------------------------------------------------------------
// 3D Iridescent Liquid Bubble — Music Visualizer (C++ / native rewrite)
//
// A from-scratch native port of the original Python/pygame/PyOpenGL version,
// built specifically to be light enough to leave running indefinitely
// (e.g. as a desktop background) without eating a laptop's battery — while
// now using a 2D SDF liquid (crop empty space) for far lower GPU cost
// while keeping the iridescent droplet look and audio reactivity.
//
// What changed vs. the Python version:
//   1. No Python interpreter, no numpy allocation churn per frame — audio
//      analysis and the render loop are plain C++ / C with zero per-frame
//      heap allocations after startup.
//   2. Resolution and shader quality (raymarch steps, fbm octaves,
//      thickness steps, step size) match the Python original exactly by
//      default — see Config::render_scale and the ShaderQuality namespace.
//      render_scale controls internal raymarch resolution *within* the
//      fixed on-screen droplet square (a quality/sharpness knob), not the
//      square's on-screen size — that's viewport_size. It defaults to 1.0
//      (full quality); GPU savings come primarily from the fps cap/idle
//      throttle below instead, since a resolution cut is visible in every
//      frame and a framerate cut mostly isn't.
//   3. Framerate is capped (default 25fps vs. Python's uncapped ~60fps+)
//      and automatically drops to an idle rate when the audio is quiet for
//      a few seconds, snapping back the instant sound returns. This is
//      where the real resource savings come from by default.
//   4. 2x supersampling by default (SS_SAMPLES) — the Python version has
//      zero anti-aliasing (one raymarch sample per pixel, hard edges on the
//      bubble's silhouette). This renders each pixel from jittered
//      sub-pixel offsets and averages them, which is strictly better
//      quality than the original at a modest, controllable cost.
//   5. Uses PortAudio directly (same library the Python version wrapped via
//      `sounddevice`) with a small hand-rolled radix-2 FFT — no dependency
//      on numpy/scipy.
//
// Resource-saving knobs, if you want to trade quality back for less GPU/CPU
// use on weaker hardware: Config::render_scale (<1.0 renders at reduced
// resolution *within the fixed on-screen square* and upscales — a
// sharpness/quality trade, defaults to 1.0/full quality), Config::target_fps
// / idle_fps (lower = lighter, no visual-quality cost per-frame — the
// preferred lever), Config::viewport_size (smaller on-screen square = fewer
// pixels total, also no quality cost), ShaderQuality::SS_SAMPLES (1 = off).
// All of the widget/layout sizes are also independently tunable via a
// config file — see dashboard.conf.example and load_config_file() below.
//
// Build:  see build.sh / README.md in this folder.
// ---------------------------------------------------------------------------

#include <GL/glew.h>
#include <GLFW/glfw3.h>

#include <portaudio.h>

#include <algorithm>
#include <atomic>
#include <cmath>
#include <complex>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <mutex>
#include <sstream>
#include <string>
#include <vector>

#include "hud.h"
#include "stats.h"
#include "terminal.h"

// ---------------------------------------------------------------------------
// Tunables — this is the "lightweight dial". Turn these down further for
// even less GPU/CPU use, or up if you have headroom to spare.
// ---------------------------------------------------------------------------
namespace Config {
    int   window_w          = 900;
    int   window_h          = 900;
    float render_scale      = 1.0f;   // internal render res = droplet_viewport * this.
                                       // This does NOT change the on-screen
                                       // size of the droplet's square — that's
                                       // fixed by viewport_size. It changes
                                       // how many pixels get raymarched
                                       // *within* that fixed square before a
                                       // bicubic upscale fills the rest, i.e.
                                       // it's a quality/sharpness knob, not a
                                       // box-size knob. Kept at 1.0 (full
                                       // resolution, full quality) by
                                       // default. Lower it only if you
                                       // deliberately want to trade droplet
                                       // sharpness for less GPU cost — for
                                       // GPU savings without a quality
                                       // trade-off, prefer target_fps/
                                       // idle_fps or a smaller viewport_size
                                       // instead.
    int   target_fps        = 25;     // full framerate while audio is active
    int   idle_fps          = 12;     // still throttle when quiet (wallpaper)
    float idle_after_secs   = 2.5f;   // drop to idle after brief silence
    int   audio_device      = -1;     // -1 = default input device
    int   sample_rate       = 44100;
    int   block_size        = 4096;   // power of 2; larger = fewer FFT runs/sec
                                       // (CPU only; visual quality unchanged)

    // --- Dashboard ---
    bool  dashboard         = true;   // fullscreen dashboard layout (HUD + centered droplet)
    bool  fullscreen        = true;   // dashboard implies fullscreen by default
    int   viewport_size     = 440;    // droplet viewport side length, px — this
                                       // is the "area of the visualizer" on
                                       // screen (and what gets raymarched;
                                       // smaller = less GPU cost). 310-440 is
                                       // a good compact range; see
                                       // droplet_zoom below for why changing
                                       // this doesn't also change the
                                       // droplet's on-screen size — the auto-
                                       // zoom keeps that constant. 520-720 if
                                       // you want a large, roomy box instead.
    float droplet_zoom_reference = 620.0f; // the viewport_size the droplet's
                                       // look (camera distance, SDF radius,
                                       // FOV) was originally tuned at. Do not
                                       // change this unless you also want to
                                       // re-tune the shader — it's the
                                       // baseline compute_zoom() scales
                                       // against, not a "default size".
    float droplet_zoom_override = -1.0f; // -1 = auto (see compute_zoom() in
                                       // main()): zoom is derived from
                                       // viewport_size vs. the reference
                                       // above, so a smaller box
                                       // automatically zooms the camera in
                                       // to keep the droplet's on-screen
                                       // size roughly constant. Set this to
                                       // a positive number instead to pick
                                       // the zoom manually (1.0 = shader's
                                       // native framing, >1 = zoomed in,
                                       // <1 = zoomed out).
    std::string location    = "";     // top-right location label; falls back to DASH_LOCATION
    std::string font_path   = "";     // explicit monospace TTF override for the terminal panel; auto-detected via fontconfig if empty

    // --- Widget/layout sizing (all overridable via config file, see
    // load_config_file() below and dashboard.conf.example) ---
    float hud_pad           = 28.0f;  // outer margin around every HUD panel
    float hud_panel_w       = 340.0f; // width of the network/system/clock panels
    float hud_text_scale    = 2.0f;   // glyph pixel scale for normal HUD text
    float clock_text_scale  = 2.8f;   // glyph pixel scale for the big clock line
                                       // (absolute scale, not a multiplier of
                                       // hud_text_scale — matches the original
                                       // look of hud_text_scale=2.0 * 1.4)

    float terminal_w_pct    = 0.32f;  // terminal panel width, as a fraction of window width
    float terminal_h_pct    = 0.34f;  // terminal panel height, as a fraction of window height
    float terminal_min_w    = 360.0f; // floor on terminal panel width, px
    float terminal_min_h    = 240.0f; // floor on terminal panel height, px
    float terminal_font_px  = 15.0f;  // terminal glyph size, px (bigger = fewer rows/cols)

    std::string config_path = "";     // explicit --config override
}

// Shader "quality" knobs, separated so they're easy to find/tune.
//
// render_scale defaults to 1.0 (full resolution), so these are restored to
// match the Python original exactly — there's no per-pixel budget to claw
// back savings from here; use target_fps/idle_fps or viewport_size instead
// if you want lighter GPU/CPU use.
namespace ShaderQuality {
    const int   RAYMARCH_STEPS = 66;
    const int   FBM_OCTAVES    = 2;
    const int   THICKNESS_STEPS = 12;
    const float STEP_MULT      = 0.72f;
    const int   SS_SAMPLES     = 2;    // keep AA on the 3D silhouette
}

// ---------------------------------------------------------------------------
// Minimal radix-2 FFT (replaces numpy.fft.rfft). block_size must be a
// power of two (2048 by default, same as the Python version).
// ---------------------------------------------------------------------------
static void fft_radix2(std::vector<std::complex<double>>& a) {
    size_t n = a.size();
    if (n <= 1) return;
    for (size_t i = 1, j = 0; i < n; i++) {
        size_t bit = n >> 1;
        for (; j & bit; bit >>= 1) j ^= bit;
        j ^= bit;
        if (i < j) std::swap(a[i], a[j]);
    }
    for (size_t len = 2; len <= n; len <<= 1) {
        double ang = -2 * M_PI / (double)len;
        std::complex<double> wlen(std::cos(ang), std::sin(ang));
        for (size_t i = 0; i < n; i += len) {
            std::complex<double> w(1);
            for (size_t k = 0; k < len / 2; k++) {
                auto u = a[i + k];
                auto v = a[i + k + len / 2] * w;
                a[i + k] = u + v;
                a[i + k + len / 2] = u - v;
                w *= wlen;
            }
        }
    }
}

// ---------------------------------------------------------------------------
// Self-calibrating 0..1 normalizer (direct port of Python's AdaptiveRange)
// ---------------------------------------------------------------------------
struct AdaptiveRange {
    bool has_range = false;
    double lo = 0, hi = 0;
    double relax = 0.0025;

    double normalize(double x) {
        if (!has_range) {
            lo = x;
            hi = x + 1e-6;
            has_range = true;
            return 0.5;
        }
        if (x > hi) hi = x; else hi += (x - hi) * relax;
        if (x < lo) lo = x; else lo += (x - lo) * relax;
        double span = hi - lo;
        if (span < 1e-9) return 0.5;
        double v = (x - lo) / span;
        return std::clamp(v, 0.0, 1.0);
    }
};

// ---------------------------------------------------------------------------
// Mood wheel / emotion palette (direct port of Python's EMOTIONS table)
// ---------------------------------------------------------------------------
struct Emotion { const char* name; double valence, arousal, hueA, hueB; };

static const Emotion EMOTIONS[] = {
    {"Happiness & Joy",                  0.90, 0.75, 0.133, 0.078},
    {"Excitement & Energy",              0.70, 0.95, 0.833, 0.153},
    {"Motivation & Determination",       0.60, 0.85, 0.033, 0.133},
    {"Freedom & Liberation",             0.75, 0.65, 0.556, 0.125},
    {"Wonder & Awe",                     0.62, 0.60, 0.736, 0.514},
    {"Surprise & Tension",               0.45, 0.85, 0.208, 0.861},
    {"Anger & Aggression",               0.08, 0.95, 0.986, 0.042},
    {"Fear & Anxiety",                   0.15, 0.80, 0.250, 0.750},
    {"Confusion & Emotional Complexity", 0.35, 0.55, 0.486, 0.861},
    {"Darkness & Mystery",               0.20, 0.40, 0.750, 0.792},
    {"Sadness & Melancholy",             0.15, 0.20, 0.689, 0.736},
    {"Thoughtfulness & Introspection",   0.40, 0.25, 0.694, 0.583},
    {"Nostalgia & Memory",               0.55, 0.30, 0.611, 0.514},
    {"Peace & Calm",                     0.70, 0.15, 0.483, 0.417},
    {"Tenderness & Innocence",           0.80, 0.20, 0.944, 0.736},
    {"Comfort & Warmth",                 0.85, 0.30, 0.111, 0.050},
    {"Love & Affection",                 0.88, 0.45, 0.917, 0.764},
    {"Transcendence & Spirituality",     0.75, 0.52, 0.750, 0.139},
};
static const int NUM_EMOTIONS = sizeof(EMOTIONS) / sizeof(EMOTIONS[0]);

static double wheel_angle(double valence, double arousal) {
    double deg = std::atan2(arousal - 0.5, valence - 0.5) * 180.0 / M_PI;
    deg = std::fmod(deg, 360.0);
    if (deg < 0) deg += 360.0;
    return deg;
}

static double circular_lerp(double a, double b, double t) {
    // Shortest-path circular interpolation on [0,1).
    double diff = std::fmod((b - a + 0.5), 1.0) - 0.5;
    double v = std::fmod(a + diff * t, 1.0);
    if (v < 0) v += 1.0;
    return v;
}

struct WheelEntry { double angle, hueA, hueB; std::string name; };
static std::vector<WheelEntry> g_wheel;

static void build_wheel() {
    g_wheel.clear();
    for (int i = 0; i < NUM_EMOTIONS; i++) {
        const Emotion& e = EMOTIONS[i];
        g_wheel.push_back({wheel_angle(e.valence, e.arousal), e.hueA, e.hueB, e.name});
    }
    std::sort(g_wheel.begin(), g_wheel.end(),
              [](const WheelEntry& a, const WheelEntry& b) { return a.angle < b.angle; });
}

// ---------------------------------------------------------------------------
// AudioAnalyzer — PortAudio capture + feature extraction + emotion classify
// ---------------------------------------------------------------------------
class AudioAnalyzer {
public:
    // Smoothed audio-reactive features fed straight to the shader
    std::atomic<float> volume{0}, bass{0}, mid{0}, high{0}, beat{0};
    std::atomic<float> hueA{0.483f}, hueB{0.417f};
    std::string top_emotion = "Peace & Calm";

    bool start(int device_index, int sample_rate, int block_size) {
        sr_ = sample_rate;
        block_ = block_size;
        latest_.assign(block_size, 0.0f);
        window_.resize(block_size);
        for (int i = 0; i < block_size; i++)
            window_[i] = 0.5f * (1.0f - std::cos(2.0 * M_PI * i / (block_size - 1))); // Hann

        PaError err = Pa_Initialize();
        if (err != paNoError) { fprintf(stderr, "PortAudio init failed: %s\n", Pa_GetErrorText(err)); return false; }

        PaStreamParameters inParams{};
        inParams.device = (device_index >= 0) ? device_index : Pa_GetDefaultInputDevice();
        if (inParams.device == paNoDevice) { fprintf(stderr, "No default input device.\n"); return false; }
        inParams.channelCount = 1;
        inParams.sampleFormat = paFloat32;
        inParams.suggestedLatency = Pa_GetDeviceInfo(inParams.device)->defaultLowInputLatency;
        inParams.hostApiSpecificStreamInfo = nullptr;

        err = Pa_OpenStream(&stream_, &inParams, nullptr, sample_rate, block_size,
                             paClipOff, &AudioAnalyzer::paCallback, this);
        if (err != paNoError) { fprintf(stderr, "Pa_OpenStream failed: %s\n", Pa_GetErrorText(err)); return false; }

        err = Pa_StartStream(stream_);
        if (err != paNoError) { fprintf(stderr, "Pa_StartStream failed: %s\n", Pa_GetErrorText(err)); return false; }

        build_wheel();
        double a0 = wheel_angle(0.70, 0.15);
        mood_vec_[0] = std::cos(a0 * M_PI / 180.0);
        mood_vec_[1] = std::sin(a0 * M_PI / 180.0);
        smoothed_hue_a_ = hueA;
        smoothed_hue_b_ = hueB;

        // Preallocate FFT / spectrum / work buffers once — update() never
        // allocates after this point.
        fft_buf_.assign(block_size, {0.0, 0.0});
        spectrum_.assign(block_size / 2 + 1, 0.0);
        prev_spectrum_.assign(block_size / 2 + 1, 0.0);
        work_.assign(block_size, 0.0f);

        // Precompute band bin ranges (inclusive start, exclusive end).
        auto bin_of = [&](double hz) {
            int b = (int)std::lround(hz * block_size / (double)sample_rate);
            return std::clamp(b, 0, block_size / 2 + 1);
        };
        bin_bass0_ = bin_of(30);   bin_bass1_ = bin_of(200);
        bin_mid0_  = bin_of(200);  bin_mid1_  = bin_of(1800);
        bin_high0_ = bin_of(1800); bin_high1_ = bin_of(10000);
        return true;
    }

    void stop() {
        if (stream_) { Pa_StopStream(stream_); Pa_CloseStream(stream_); stream_ = nullptr; }
        Pa_Terminate();
    }

    // Call once per render frame. Returns true if audio is "active" (used
    // for the idle-framerate throttle).
    //
    // Zero per-frame heap allocations: fft_buf_ / spectrum_ / work_ are
    // pre-sized in start(). Band bin ranges are precomputed so we never
    // re-evaluate frequency-of-bin inside the hot loop.
    bool update() {
        // Copy under lock into preallocated work_ (no realloc after start).
        {
            std::lock_guard<std::mutex> lk(mtx_);
            if ((int)work_.size() != (int)latest_.size()) work_.resize(latest_.size());
            std::memcpy(work_.data(), latest_.data(), latest_.size() * sizeof(float));
        }
        const int n = (int)work_.size();
        if (n <= 0) return false;

        float peak = 0.0f;
        double sumsq = 0.0;
        for (int i = 0; i < n; i++) {
            float v = work_[i];
            peak = std::max(peak, std::fabs(v));
            sumsq += (double)v * v;
        }

        if (peak < 0.0055f) {
            // Silent path: only exponential decay — no FFT, no emotion work.
            volume = volume * 0.88f;
            bass   = bass   * 0.86f;
            mid    = mid    * 0.86f;
            high   = high   * 0.86f;
            beat   = beat   * 0.80f;
            return false;
        }

        // Windowed in-place FFT into preallocated fft_buf_
        if ((int)fft_buf_.size() != block_) fft_buf_.assign(block_, {0.0, 0.0});
        const int nfft = std::min(n, block_);
        for (int i = 0; i < nfft; i++)
            fft_buf_[i] = std::complex<double>(work_[i] * window_[i], 0.0);
        for (int i = nfft; i < block_; i++)
            fft_buf_[i] = {0.0, 0.0};
        fft_radix2(fft_buf_);

        const int nbins = block_ / 2 + 1;
        if ((int)spectrum_.size() != nbins) spectrum_.assign(nbins, 0.0);
        for (int i = 0; i < nbins; i++) spectrum_[i] = std::abs(fft_buf_[i]);

        auto band_energy = [&](int i0, int i1) {
            double sum = 0.0; int cnt = 0;
            i0 = std::max(0, i0); i1 = std::min(nbins, i1);
            for (int i = i0; i < i1; i++) { sum += spectrum_[i] * spectrum_[i]; cnt++; }
            if (cnt == 0) return 0.0;
            return std::sqrt(sum / cnt);
        };

        double raw_bass = band_energy(bin_bass0_, bin_bass1_);
        double raw_mid  = band_energy(bin_mid0_,  bin_mid1_);
        double raw_high = band_energy(bin_high0_, bin_high1_);
        double raw_vol  = std::sqrt(sumsq / n);

        auto soft_scale = [](double x, double gain, double max_val = 1.0) {
            double v = x * gain;
            if (v > 0.6) v = 0.6 + (v - 0.6) * 0.35;
            return std::min(v, max_val);
        };

        double target_vol  = soft_scale(raw_vol,  7.15);
        double target_bass = soft_scale(raw_bass, 5.2);
        double target_mid  = soft_scale(raw_mid,  5.85);
        double target_high = soft_scale(raw_high, 7.15);

        auto smooth = [](float cur, double target, double attack, double release) {
            if (target > cur) return (float)(cur + (target - cur) * attack);
            return (float)(cur + (target - cur) * release);
        };

        volume = smooth(volume, target_vol, 0.16, 0.032);
        bass   = smooth(bass,   target_bass, 0.18, 0.038);
        mid    = smooth(mid,    target_mid, 0.16, 0.04);
        high   = smooth(high,   target_high, 0.16, 0.04);

        float b = bass;
        double bass_delta = std::max(0.0, (double)b - prev_bass_);
        prev_bass_ = b;
        double beat_target = (bass_delta > 0.019) ? std::min(bass_delta * 2.8, 0.95) : 0.0;
        beat = smooth(beat, beat_target, 0.36, 0.055);

        // --- Timbral features for emotion classification ---
        double total_energy = 1e-9;
        for (int i = 0; i < nbins; i++) total_energy += spectrum_[i];

        double centroid = 0.0;
        const double bin_hz = (double)sr_ / block_;
        for (int i = 0; i < nbins; i++) centroid += (i * bin_hz) * spectrum_[i];
        centroid /= total_energy;
        double target_brightness = range_brightness_.normalize(centroid);

        double flux_ratio = 0.0;
        if ((int)prev_spectrum_.size() == nbins) {
            double flux = 0.0;
            for (int i = 0; i < nbins; i++)
                flux += std::max(0.0, spectrum_[i] - prev_spectrum_[i]);
            flux_ratio = flux / total_energy;
        }
        if ((int)prev_spectrum_.size() != nbins) prev_spectrum_.assign(nbins, 0.0);
        std::memcpy(prev_spectrum_.data(), spectrum_.data(), nbins * sizeof(double));
        double target_tension = range_tension_.normalize(flux_ratio);

        double band_total = raw_bass + raw_mid + raw_high + 1e-9;
        double bass_ratio = raw_bass / band_total;
        double target_warmth = range_warmth_.normalize(bass_ratio);

        double geo_sum_log = 0.0, arith_sum = 0.0;
        for (int i = 0; i < nbins; i++) {
            double m = spectrum_[i] + 1e-9;
            geo_sum_log += std::log(m);
            arith_sum += m;
        }
        double geo_mean = std::exp(geo_sum_log / nbins);
        double arith_mean = arith_sum / nbins;
        double flatness_ratio = geo_mean / arith_mean;
        double target_flatness = range_flatness_.normalize(flatness_ratio);

        double arousal_raw = raw_vol * 0.7 + raw_bass * 0.3;
        double target_arousal = range_arousal_.normalize(arousal_raw);

        auto smoothd = [](double cur, double target, double attack, double release) {
            if (target > cur) return cur + (target - cur) * attack;
            return cur + (target - cur) * release;
        };
        brightness_ = smoothd(brightness_, target_brightness, 0.06, 0.025);
        tension_    = smoothd(tension_,    target_tension,    0.12, 0.04);
        warmth_     = smoothd(warmth_,     target_warmth,     0.04, 0.018);
        flatness_   = smoothd(flatness_,   target_flatness,   0.06, 0.025);
        arousal_    = smoothd(arousal_,    target_arousal,    0.08, 0.02);

        classify_emotion();
        return true;
    }

private:
    static int paCallback(const void* input, void*, unsigned long frameCount,
                           const PaStreamCallbackTimeInfo*, PaStreamCallbackFlags, void* userData) {
        auto* self = static_cast<AudioAnalyzer*>(userData);
        const float* in = static_cast<const float*>(input);
        if (in) {
            std::lock_guard<std::mutex> lk(self->mtx_);
            if ((long)self->latest_.size() != (long)frameCount) self->latest_.resize(frameCount);
            std::memcpy(self->latest_.data(), in, frameCount * sizeof(float));
        }
        return paContinue;
    }

    void classify_emotion() {
        double valence = 0.5
            + (brightness_ - 0.5) * 0.45
            - (tension_    - 0.5) * 0.55
            - (flatness_   - 0.5) * 0.25
            + (warmth_     - 0.5) * 0.15;
        valence = std::clamp(valence, 0.0, 1.0);
        double arousal = arousal_;

        double target_angle_deg = wheel_angle(valence, arousal);
        double target_angle = target_angle_deg * M_PI / 180.0;

        double radius = std::hypot(valence - 0.5, arousal - 0.5);
        double confidence = std::clamp(radius / 0.22, 0.0, 1.0);
        // Slightly slower mood-vector tracking so the wheel angle (and thus
        // the raw hue targets) itself drifts more gently; the visible colour
        // is already rate-limited below, but quieter targets reduce the
        // frequency of large hue-distance events that need heavy easing.
        double rate = 0.005 + confidence * 0.028;

        double tx = std::cos(target_angle), ty = std::sin(target_angle);
        mood_vec_[0] = mood_vec_[0] * (1.0 - rate) + tx * rate;
        mood_vec_[1] = mood_vec_[1] * (1.0 - rate) + ty * rate;
        double norm = std::hypot(mood_vec_[0], mood_vec_[1]);
        if (norm > 1e-9) { mood_vec_[0] /= norm; mood_vec_[1] /= norm; }

        double smoothed_angle = std::atan2(mood_vec_[1], mood_vec_[0]) * 180.0 / M_PI;
        smoothed_angle = std::fmod(smoothed_angle, 360.0);
        if (smoothed_angle < 0) smoothed_angle += 360.0;

        int n = (int)g_wheel.size();
        // np.searchsorted(angles, target, side='left'): first index whose
        // angle is >= target; if none, wraps to 0 (== len % n).
        int idx1 = 0;
        bool found = false;
        for (int i = 0; i < n; i++) {
            if (smoothed_angle <= g_wheel[i].angle) { idx1 = i; found = true; break; }
        }
        if (!found) idx1 = 0;
        idx1 = idx1 % n;
        int idx0 = (idx1 - 1 + n) % n;

        double a0 = g_wheel[idx0].angle, a1 = g_wheel[idx1].angle;
        double span = std::fmod(a1 - a0, 360.0);
        if (span < 0) span += 360.0;
        double t;
        if (span < 1e-6) t = 0.0;
        else {
            double d = std::fmod(smoothed_angle - a0, 360.0);
            if (d < 0) d += 360.0;
            t = d / span;
        }
        t = std::clamp(t, 0.0, 1.0);

        double rawHueA = circular_lerp(g_wheel[idx0].hueA, g_wheel[idx1].hueA, t);
        double rawHueB = circular_lerp(g_wheel[idx0].hueB, g_wheel[idx1].hueB, t);

        // Smooth the OUTPUT colour itself, not just the wheel position.
        // Neighbouring emotions can sit at nearly the same angle yet carry
        // very different hue pairs — a narrow angular gap with a large
        // colour jump. Smoothing only mood_vec_ lets the displayed colour
        // snap the moment the angle crosses that boundary.
        //
        // We therefore rate-limit the visible hues with a slow circular
        // crossfade. The rate is adaptive: small hue deltas ease a little
        // faster (still gradual), large deltas ease much more slowly so the
        // existing gradient morphs in place rather than one palette popping
        // over / sliding in from the sides. Goal is continuous, sleek
        // number-driven colour change with no hard spatial hand-off.
        auto circ_dist = [](double a, double b) {
            double d = std::fmod(std::fabs(b - a), 1.0);
            if (d > 0.5) d = 1.0 - d;
            return d;
        };
        double distA = circ_dist(smoothed_hue_a_, rawHueA);
        double distB = circ_dist(smoothed_hue_b_, rawHueB);
        double maxDist = std::max(distA, distB);
        // Base rate ~0.009 (≈ few-second full transitions at 24 fps).
        // When max circular distance is large, drop toward ~0.0035 so the
        // morph stays invisible as a discrete switch.
        const double kBaseRate = 0.009;
        const double kMinRate  = 0.0035;
        double hueRate = kBaseRate;
        if (maxDist > 0.08)
            hueRate = kBaseRate + (kMinRate - kBaseRate) * std::clamp((maxDist - 0.08) / 0.35, 0.0, 1.0);

        smoothed_hue_a_ = circular_lerp(smoothed_hue_a_, rawHueA, hueRate);
        smoothed_hue_b_ = circular_lerp(smoothed_hue_b_, rawHueB, hueRate);

        hueA = (float)smoothed_hue_a_;
        hueB = (float)smoothed_hue_b_;
        top_emotion = (t < 0.5) ? g_wheel[idx0].name : g_wheel[idx1].name;
    }

    PaStream* stream_ = nullptr;
    std::mutex mtx_;
    std::vector<float> latest_;
    std::vector<float> window_;
    std::vector<float> work_;                      // copy of latest_ without alloc
    std::vector<std::complex<double>> fft_buf_;    // preallocated FFT workspace
    std::vector<double> spectrum_;                 // preallocated magnitude spectrum
    int sr_ = 44100, block_ = 2048;
    int bin_bass0_ = 0, bin_bass1_ = 0;
    int bin_mid0_  = 0, bin_mid1_  = 0;
    int bin_high0_ = 0, bin_high1_ = 0;

    double prev_bass_ = 0.0;
    double brightness_ = 0.4, tension_ = 0.0, warmth_ = 0.4, flatness_ = 0.3, arousal_ = 0.3;
    std::vector<double> prev_spectrum_;
    AdaptiveRange range_arousal_, range_brightness_, range_tension_, range_warmth_, range_flatness_;
    double mood_vec_[2] = {0, 0};
    double smoothed_hue_a_ = 0.483, smoothed_hue_b_ = 0.417; // overwritten properly in start()
};

// ---------------------------------------------------------------------------
// Shaders — same visual logic as the Python version; only the tunables in
// ShaderQuality above have changed (steps/octaves), which is what actually
// buys back most of the GPU headroom.
// ---------------------------------------------------------------------------
static const char* VERTEX_SHADER = R"GLSL(
#version 330 core
layout(location = 0) in vec2 position;
void main() { gl_Position = vec4(position, 0.0, 1.0); }
)GLSL";

// Fragment shader built at runtime so the step/octave counts come from
// ShaderQuality without duplicating the whole string per config.
static std::string build_fragment_shader() {
    int ss = ShaderQuality::SS_SAMPLES;
    if (ss != 1 && ss != 2 && ss != 4) ss = 2;

    char header[400];
    std::snprintf(header, sizeof(header),
        "#version 330 core\n"
        "#define RAYMARCH_STEPS %d\n"
        "#define FBM_OCTAVES %d\n"
        "#define THICKNESS_STEPS %d\n"
        "#define STEP_MULT %f\n"
        "#define SS_SAMPLES %d\n",
        ShaderQuality::RAYMARCH_STEPS, ShaderQuality::FBM_OCTAVES,
        ShaderQuality::THICKNESS_STEPS, ShaderQuality::STEP_MULT, ss);

    std::string offsets;
    if (ss == 1) {
        offsets = "const vec2 ssOffsets[1] = vec2[1](vec2(0.5, 0.5));\n";
    } else if (ss == 2) {
        offsets = "const vec2 ssOffsets[2] = vec2[2](vec2(0.25, 0.25), vec2(0.75, 0.75));\n";
    } else {
        offsets = "const vec2 ssOffsets[4] = vec2[4](vec2(0.25, 0.25), vec2(0.75, 0.25), "
                   "vec2(0.25, 0.75), vec2(0.75, 0.75));\n";
    }

    static const char* body = R"GLSL(
out vec4 FragColor;

uniform vec2  iResolution;
uniform vec2  uViewportOrigin; // bottom-left of the current glViewport, in window px.
                                // gl_FragCoord is always window-relative regardless of
                                // glViewport, so we must subtract this before any UV
                                // math that assumes a 0..iResolution range — otherwise
                                // the droplet renders shifted/clipped whenever the
                                // viewport isn't flush with the window origin (i.e.
                                // whenever it's centered in dashboard mode).
uniform float iTime;
uniform float iVolume;
uniform float iBass;
uniform float iMid;
uniform float iHigh;
uniform float iBeat;
uniform float iHueA;
uniform float iHueB;
uniform float uDropletZoom; // >1 = camera zooms in on the droplet. Lets a
                             // smaller on-screen box (Config::viewport_size)
                             // still show a droplet of roughly the same
                             // absolute on-screen size as a larger box would
                             // — see shade() below and Config::viewport_size
                             // in the C++ source for how this is computed.

// --- 3D value noise / fbm (restored) ---
float hash13(vec3 p) {
    p = fract(p * 0.3183099 + vec3(0.1, 0.2, 0.3));
    p *= 17.0;
    return fract(p.x * p.y * p.z * (p.x + p.y + p.z));
}

float noise(vec3 p) {
    vec3 i = floor(p);
    vec3 f = fract(p);
    f = f * f * (3.0 - 2.0 * f);
    return mix(mix(mix(hash13(i + vec3(0,0,0)), hash13(i + vec3(1,0,0)), f.x),
                   mix(hash13(i + vec3(0,1,0)), hash13(i + vec3(1,1,0)), f.x), f.y),
               mix(mix(hash13(i + vec3(0,0,1)), hash13(i + vec3(1,0,1)), f.x),
                   mix(hash13(i + vec3(0,1,1)), hash13(i + vec3(1,1,1)), f.x), f.y), f.z);
}

float fbm(vec3 p) {
    float v = 0.0;
    float a = 0.5;
    for (int i = 0; i < FBM_OCTAVES; i++) {
        v += a * noise(p);
        p = p * 2.02 + vec3(100.0);
        a *= 0.5;
    }
    return v;
}

vec3 flowOffset(float t, float seed) {
    float x = sin(t * 0.31 + seed) * 0.55 + sin(t * 0.17 + seed * 1.3) * 0.35;
    float y = cos(t * 0.27 + seed * 0.7) * 0.50 + sin(t * 0.19 + seed * 2.1) * 0.30;
    float z = sin(t * 0.23 + seed * 1.9) * 0.45 + cos(t * 0.13 + seed * 0.5) * 0.25;
    return vec3(x, y, z);
}

float map(vec3 p) {
    float sizeEnergy = iVolume * 0.45 + iBass * 0.30 + iBeat * 0.15;
    sizeEnergy = clamp(sizeEnergy, 0.0, 1.0);
    float eSmooth = smoothstep(0.0, 0.85, sizeEnergy);

    float waveEnergy = iVolume * 0.55 + iBass * 0.55 + iBeat * 0.45 + iHigh * 0.25;
    waveEnergy = clamp(waveEnergy, 0.0, 1.0);
    float wSmooth = smoothstep(0.0, 0.75, waveEnergy);

    float warp = 0.16 + wSmooth * 0.62;
    vec3 q = p;

    float flowSpeed = 1.0 + wSmooth * 1.6;
    vec3 f1 = flowOffset(iTime * flowSpeed, 0.0);
    vec3 f2 = flowOffset(iTime * flowSpeed, 3.1);

    float waveFreq = 0.55 + wSmooth * 0.5;
    q += (fbm(p * waveFreq + f1) - 0.5) * warp;
    q += (fbm(p * (waveFreq * 1.9) + f2) - 0.5) * warp * 0.45;

    float radius = 0.82 + eSmooth * 0.12;
    radius = clamp(radius, 0.74, 1.0);

    float displace = (fbm(q * 0.6 + f1 * 0.3) - 0.45) * (0.16 + wSmooth * 0.55);

    return length(q) - (radius + displace);
}

vec3 calcNormal(vec3 p) {
    vec2 e = vec2(0.0015, 0.0);
    return normalize(vec3(
        map(p + e.xyy) - map(p - e.xyy),
        map(p + e.yxy) - map(p - e.yxy),
        map(p + e.yyx) - map(p - e.yyx)
    ));
}

vec3 hsv2rgb(vec3 c) {
    vec4 K = vec4(1.0, 2.0/3.0, 1.0/3.0, 3.0);
    vec3 p = abs(fract(c.xxx + K.xyz) * 6.0 - K.www);
    return c.z * mix(K.xxx, clamp(p - K.xxx, 0.0, 1.0), c.y);
}

vec3 environment(vec3 dir, float time, float edgeFactor) {
    float a = dir.x * 0.55 + dir.y * 0.40 + dir.z * 0.22;
    float b = dir.y * 0.50 - dir.x * 0.30 + dir.z * 0.18;
    float shimmer = iBass * 0.012 + iMid * 0.018 + iHigh * 0.025;
    float mixT  = 0.5 + 0.5 * sin(a * 1.6 + b * 1.1 + time * 0.09);
    float mixT2 = 0.5 + 0.5 * cos(a * 0.9 - b * 1.3 + time * 0.055);
    float hA = fract(iHueA + shimmer * sin(time * 0.28 + b * 2.0) * 0.35);
    float hB = fract(iHueB - shimmer * cos(time * 0.24 + a * 2.0) * 0.35);
    float hMid = fract(mix(hA, hB, 0.5) + (fract(a * 0.7 + b * 0.3 + time * 0.015) - 0.5) * 0.06);
    vec3 col1 = hsv2rgb(vec3(hA,   0.95, 1.0));
    vec3 col2 = hsv2rgb(vec3(hB,   0.95, 1.0));
    vec3 col3 = hsv2rgb(vec3(hMid, 0.90, 1.0));
    vec3 mixed = mix(mix(col1, col2, mixT), col3, 0.28 + 0.12 * mixT2);
    float edgeBoost = 0.7 + edgeFactor * 5.0;
    return mixed * edgeBoost;
}

vec3 shade(vec2 fragCoord) {
    vec2 uv = (fragCoord - 0.5 * iResolution.xy) / min(iResolution.x, iResolution.y);

    // Zoom: divide uv by uDropletZoom *before* anything else uses it, so
    // both the ray direction and the background-crop radius below scale
    // together. uDropletZoom > 1 narrows the effective FOV (camera zooms
    // in), making the same droplet fill more of a smaller on-screen box —
    // this is what keeps the droplet's absolute on-screen size roughly
    // constant as Config::viewport_size shrinks, instead of shrinking the
    // droplet along with the box.
    uv /= max(uDropletZoom, 0.0001);

    // Crop: empty space around the droplet — same black, no raymarch.
    // Conservative bound so lobes never get clipped.
    float uvLen = length(uv);
    if (uvLen > 1.15) {
        float bg = 1.0 - uvLen * 0.25;
        return vec3(0.005, 0.003, 0.006) * max(bg, 0.0);
    }

    vec3 ro = vec3(0.0, 0.0, -4.5);
    vec3 rd = normalize(vec3(uv, 1.25));

    float t = 0.0;
    for (int i = 0; i < RAYMARCH_STEPS; i++) {
        vec3 p = ro + rd * t;
        float d = map(p);
        if (d < 0.001 || t > 12.0) break;
        t += d * STEP_MULT;
    }

    vec3 color = vec3(0.0);

    if (t < 12.0) {
        vec3 p = ro + rd * t;
        vec3 n = calcNormal(p);
        vec3 viewDir = -rd;
        float fresnel = pow(1.0 - max(0.0, dot(viewDir, n)), 3.5);

        float grazing = 1.0 - max(0.0, dot(viewDir, n));
        float innerRadius = 0.046;
        float edgeFactor = smoothstep(innerRadius, 1.0, grazing);

        float thickness = 0.0;
        {
            vec3 pi = p + rd * 0.025;
            for (int i = 0; i < THICKNESS_STEPS; i++) {
                float di = map(pi);
                if (di > 0.0) break;
                float step = clamp(-di, 0.003, 0.12);
                pi += rd * step;
                thickness += step;
            }
        }

        float alpha = exp(-thickness * 2.5);
        float edgeGlow = pow(edgeFactor, 0.8) * (0.7 + 0.3 * fresnel);
        float rimLight = pow(fresnel, 0.9) * 2.5;

        vec3 sampleDir = normalize(n + rd * 0.15);
        vec3 envColor = environment(sampleDir, iTime, edgeGlow);

        float reflectivity = mix(0.25, 0.9, pow(edgeFactor, 0.6) * 0.8 + 0.2);
        vec3 surfaceColor = envColor * reflectivity * 1.5;
        vec3 edgeGlowColor = envColor * rimLight * 2.2;
        edgeGlowColor *= (0.8 + 0.4 * fresnel);

        vec3 finalColor = mix(vec3(0.003, 0.0015, 0.003), surfaceColor, alpha);
        finalColor += edgeGlowColor * edgeFactor * alpha;

        float edgeBand = smoothstep(0.50, 0.92, fresnel);
        finalColor += envColor * edgeBand * 2.6 * edgeFactor;

        float bumpScale = 0.12;
        vec3 bump = vec3(
            noise(p * 10.0 + vec3(iTime * 0.7, 0.0, 0.0)),
            noise(p * 10.0 + vec3(0.0, iTime * 0.7, 13.1)),
            noise(p * 10.0 + vec3(0.0, 0.0, iTime * 0.7) + 41.0)
        ) - 0.5;
        vec3 nSpec = normalize(n + bump * bumpScale);

        vec3 keyLight  = normalize(vec3(0.4, 0.6, -0.55));
        vec3 fillLight = normalize(vec3(-0.55, -0.3, -0.5));
        vec3 h1 = normalize(keyLight + viewDir);
        vec3 h2 = normalize(fillLight + viewDir);

        float specTight1 = pow(max(0.0, dot(nSpec, h1)), 900.0);
        float specSoft1  = pow(max(0.0, dot(nSpec, h1)), 40.0);
        float specTight2 = pow(max(0.0, dot(nSpec, h2)), 750.0);
        float specSoft2  = pow(max(0.0, dot(nSpec, h2)), 30.0);
        float specEdge = 0.75 + 0.25 * edgeFactor;

        vec3 glintColor = mix(envColor, vec3(1.0), 0.55);
        finalColor += glintColor * specTight1 * 4.5 * specEdge * alpha;
        finalColor += envColor   * specSoft1  * 1.6 * specEdge * alpha;
        finalColor += glintColor * specTight2 * 3.2 * specEdge * alpha;
        finalColor += envColor   * specSoft2  * 1.2 * specEdge * alpha;

        float sparkle = pow(fresnel, 5.0) * 1.6;
        finalColor += glintColor * sparkle * edgeFactor;

        float coreMask = 1.0 - edgeFactor;
        finalColor = mix(vec3(0.0008, 0.0004, 0.0008), finalColor, 1.0 - coreMask * 0.9995);
        finalColor += envColor * (1.0 - alpha) * 0.012 * (1.0 - edgeFactor);

        color = finalColor;
    } else {
        float bg = 1.0 - length(uv) * 0.25;
        color = vec3(0.005, 0.003, 0.006) * bg;
    }

    return color;
}

void main() {
    // gl_FragCoord is window-relative, not viewport-relative — subtract the
    // viewport's origin so local coordinates always range 0..iResolution
    // regardless of where glViewport placed the droplet in the window.
    vec2 localFrag = gl_FragCoord.xy - uViewportOrigin;

    // Crop SS on empty border
    vec2 uvCenter = (localFrag - 0.5 * iResolution.xy) / min(iResolution.x, iResolution.y);
    vec3 color;
    if (length(uvCenter) > 1.18) {
        float bg = 1.0 - length(uvCenter) * 0.25;
        color = vec3(0.005, 0.003, 0.006) * max(bg, 0.0);
    } else {
        vec3 accum = vec3(0.0);
        for (int s = 0; s < SS_SAMPLES; s++) {
            vec2 fc = localFrag + ssOffsets[s] - vec2(0.5);
            accum += shade(fc);
        }
        color = accum / float(SS_SAMPLES);
    }

    float lum = dot(color, vec3(0.299, 0.587, 0.114));
    float lumMapped = lum / (1.0 + lum * 0.9);
    color *= (lumMapped / max(lum, 0.0001));
    color = pow(clamp(color, 0.0, 1.0), vec3(0.92));
    color *= 1.05;
    vec2 uvVignette = (localFrag - 0.5 * iResolution.xy) / min(iResolution.x, iResolution.y);
    float vignette = 1.0 - length(uvVignette) * 0.15;
    color *= vignette;

    FragColor = vec4(clamp(color, 0.0, 1.0), 1.0);
}
)GLSL";

    return std::string(header) + offsets + body;
}

// Blit shader (upscales the low-res offscreen render to the window).
//
// Uses a 9-tap bicubic (Catmull-Rom) filter instead of plain bilinear. This
// is the standard trick game engines use for resolution upscaling: bilinear
// interpolates linearly between texels, which on a smoothly-curved surface
// like this bubble produces visible facets/banding — that's the "blocky,
// not smooth" look. Bicubic fits a smooth curve through the texels instead,
// so gradients stay smooth AND edges stay reasonably crisp, without needing
// a separate sharpen pass that can ring/halo on a low-res source. Cost is
// still trivial next to the raymarch pass: 9 texture samples, no raymarching.
static const char* BLIT_FRAGMENT_SHADER = R"GLSL(
#version 330 core
out vec4 FragColor;
uniform sampler2D uTex;
uniform vec2 iResolution;
uniform vec2 uTexSize;   // internal (low-res) render target size
uniform vec2 uViewportOrigin; // see main fragment shader — gl_FragCoord is
                               // window-relative, not viewport-relative.

// Catmull-Rom bicubic sample, 9-tap (bilinear-hardware-assisted variant).
vec3 sampleCatmullRom(sampler2D tex, vec2 uv, vec2 texSize) {
    vec2 samplePos = uv * texSize;
    vec2 texPos1 = floor(samplePos - 0.5) + 0.5;
    vec2 f = samplePos - texPos1;

    vec2 w0 = f * (-0.5 + f * (1.0 - 0.5 * f));
    vec2 w1 = 1.0 + f * f * (-2.5 + 1.5 * f);
    vec2 w2 = f * (0.5 + f * (2.0 - 1.5 * f));
    vec2 w3 = f * f * (-0.5 + 0.5 * f);

    vec2 w12 = w1 + w2;
    vec2 offset12 = w2 / w12;

    vec2 texPos0 = (texPos1 - 1.0) / texSize;
    vec2 texPos3 = (texPos1 + 2.0) / texSize;
    vec2 texPos12 = (texPos1 + offset12) / texSize;

    vec3 result = vec3(0.0);
    result += texture(tex, vec2(texPos0.x,  texPos0.y)).rgb  * w0.x  * w0.y;
    result += texture(tex, vec2(texPos12.x, texPos0.y)).rgb  * w12.x * w0.y;
    result += texture(tex, vec2(texPos3.x,  texPos0.y)).rgb  * w3.x  * w0.y;

    result += texture(tex, vec2(texPos0.x,  texPos12.y)).rgb * w0.x  * w12.y;
    result += texture(tex, vec2(texPos12.x, texPos12.y)).rgb * w12.x * w12.y;
    result += texture(tex, vec2(texPos3.x,  texPos12.y)).rgb * w3.x  * w12.y;

    result += texture(tex, vec2(texPos0.x,  texPos3.y)).rgb  * w0.x  * w3.y;
    result += texture(tex, vec2(texPos12.x, texPos3.y)).rgb  * w12.x * w3.y;
    result += texture(tex, vec2(texPos3.x,  texPos3.y)).rgb  * w3.x  * w3.y;

    return result;
}

void main() {
    vec2 uv = (gl_FragCoord.xy - uViewportOrigin) / iResolution;
    vec3 color = sampleCatmullRom(uTex, uv, uTexSize);
    FragColor = vec4(clamp(color, 0.0, 1.0), 1.0);
}
)GLSL";

static GLuint compile_shader(GLenum type, const char* src) {
    GLuint s = glCreateShader(type);
    glShaderSource(s, 1, &src, nullptr);
    glCompileShader(s);
    GLint ok = 0;
    glGetShaderiv(s, GL_COMPILE_STATUS, &ok);
    if (!ok) {
        char log[4096];
        glGetShaderInfoLog(s, sizeof(log), nullptr, log);
        fprintf(stderr, "Shader compile error:\n%s\n", log);
        std::exit(1);
    }
    return s;
}

static GLuint link_program(const char* vs_src, const char* fs_src) {
    GLuint vs = compile_shader(GL_VERTEX_SHADER, vs_src);
    GLuint fs = compile_shader(GL_FRAGMENT_SHADER, fs_src);
    GLuint prog = glCreateProgram();
    glAttachShader(prog, vs);
    glAttachShader(prog, fs);
    glLinkProgram(prog);
    GLint ok = 0;
    glGetProgramiv(prog, GL_LINK_STATUS, &ok);
    if (!ok) {
        char log[4096];
        glGetProgramInfoLog(prog, sizeof(log), nullptr, log);
        fprintf(stderr, "Program link error:\n%s\n", log);
        std::exit(1);
    }
    glDeleteShader(vs);
    glDeleteShader(fs);
    return prog;
}

// ---------------------------------------------------------------------------
// Offscreen low-res framebuffer that we render the raymarch into, then blit
// (scaled) to the window. This is the single biggest lever for GPU cost.
// ---------------------------------------------------------------------------
struct RenderTarget {
    GLuint fbo = 0, tex = 0;
    int w = 0, h = 0;

    void create(int width, int height) {
        destroy();
        w = width; h = height;
        glGenTextures(1, &tex);
        glBindTexture(GL_TEXTURE_2D, tex);
        glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA8, w, h, 0, GL_RGBA, GL_UNSIGNED_BYTE, nullptr);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);

        glGenFramebuffers(1, &fbo);
        glBindFramebuffer(GL_FRAMEBUFFER, fbo);
        glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, tex, 0);
        GLenum status = glCheckFramebufferStatus(GL_FRAMEBUFFER);
        if (status != GL_FRAMEBUFFER_COMPLETE) {
            fprintf(stderr, "Framebuffer incomplete: 0x%x\n", status);
            std::exit(1);
        }
        glBindFramebuffer(GL_FRAMEBUFFER, 0);
    }

    void destroy() {
        if (fbo) glDeleteFramebuffers(1, &fbo);
        if (tex) glDeleteTextures(1, &tex);
        fbo = tex = 0;
    }
};

// ---------------------------------------------------------------------------
// main
// ---------------------------------------------------------------------------
static void glfw_error_callback(int code, const char* desc) {
    fprintf(stderr, "GLFW error %d: %s\n", code, desc);
}

// ---------------------------------------------------------------------------
// Dashboard HUD layout — four corner panels drawn as flat 2D quads/text.
// Called once per rendered frame (not per audio sample), but the values it
// reads (StatsSnapshot) only change ~once/second: the collector thread does
// all the actual /proc, /sys, and process-spawning work off the render
// thread, so this function itself is cheap regardless of call frequency.
// ---------------------------------------------------------------------------
// ---------------------------------------------------------------------------
// Shared HUD layout constants — kept in one place so the stats panels
// (draw_dashboard_hud) and the embedded terminal panel (main()) agree on
// exactly where things sit, instead of duplicating magic numbers in two
// places that could drift apart.
// ---------------------------------------------------------------------------
namespace HudLayout {
    // Panel/pad sizing now lives in Config (hud_pad, hud_panel_w) so it can
    // be tuned from the config file — see dashboard.conf.example. These
    // just forward to Config for call sites that want short names.
    inline float pad() { return Config::hud_pad; }
    inline float panel_w() { return Config::hud_panel_w; }

    // Bottom-right terminal panel: sized as a percentage of the window,
    // with a floor so it stays usable on small windows. All four numbers
    // (terminal_w_pct/h_pct/min_w/min_h) are config-file tunable.
    inline void terminal_rect(int win_w, int win_h, float& x, float& y, float& w, float& h) {
        w = std::max(Config::terminal_min_w, (float)win_w * Config::terminal_w_pct);
        h = std::max(Config::terminal_min_h, (float)win_h * Config::terminal_h_pct);
        x = (float)win_w - Config::hud_pad - w;
        y = (float)win_h - Config::hud_pad - h;
    }
}

// ---------------------------------------------------------------------------
// Monospace font lookup for the embedded terminal panel. Distros put fonts
// in different places, so instead of trusting a hardcoded path list, ask
// the system's own font database (fontconfig) where its monospace font
// actually lives — this is the same mechanism every other desktop app
// uses to find fonts, and works correctly on machines where our old
// hardcoded guesses (Debian/Ubuntu-style paths) didn't apply.
// ---------------------------------------------------------------------------
static bool file_readable(const std::string& path) {
    FILE* f = fopen(path.c_str(), "rb");
    if (f) { fclose(f); return true; }
    return false;
}

static std::string find_monospace_font() {
    // 1) Ask fontconfig, if it's installed (near-universal on desktop
    //    Linux). `fc-match -f "%{file}" monospace` resolves the system's
    //    actual default monospace font to a concrete file path.
    if (std::system("command -v fc-match >/dev/null 2>&1") == 0) {
        FILE* p = popen("fc-match -f '%{file}' monospace 2>/dev/null", "r");
        if (p) {
            char buf[1024] = {0};
            size_t n = fread(buf, 1, sizeof(buf) - 1, p);
            pclose(p);
            if (n > 0) {
                std::string path(buf, n);
                // Trim any trailing whitespace/newline fc-match might emit.
                while (!path.empty() && (path.back() == '\n' || path.back() == '\r' || path.back() == ' ')) {
                    path.pop_back();
                }
                if (!path.empty() && file_readable(path)) return path;
            }
        }
    }

    // 2) Fall back to a list of common hardcoded locations, for systems
    //    without fontconfig CLI tools available (unusual, but cheap to
    //    cover).
    static const char* font_candidates[] = {
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        "/usr/share/fonts/TTF/DejaVuSansMono.ttf",
        "/usr/share/fonts/dejavu/DejaVuSansMono.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
        "/usr/share/fonts/liberation/LiberationMono-Regular.ttf",
        "/usr/share/fonts/truetype/noto/NotoSansMono-Regular.ttf",
        "/usr/share/fonts/truetype/ubuntu/UbuntuMono-R.ttf",
    };
    for (const char* p : font_candidates) {
        if (file_readable(p)) return p;
    }

    return std::string(); // nothing found
}

// ---------------------------------------------------------------------------
// Config file — simple "key = value" text file so fps, the visualizer's
// area, terminal size, clock size, and the other HUD widget sizes can all
// be tuned independently without recompiling. See dashboard.conf.example
// for every supported key with comments.
//
// Precedence (lowest to highest): hardcoded Config defaults above <
// config file < CLI flags. The config file is loaded once, early in
// main(), before the existing CLI-flag loop runs — so any flag the user
// also passes still wins.
// ---------------------------------------------------------------------------
static std::string trim(const std::string& s) {
    size_t a = s.find_first_not_of(" \t\r\n");
    if (a == std::string::npos) return "";
    size_t b = s.find_last_not_of(" \t\r\n");
    return s.substr(a, b - a + 1);
}

static std::string default_config_path() {
    const char* xdg = std::getenv("XDG_CONFIG_HOME");
    std::string base;
    if (xdg && *xdg) base = xdg;
    else {
        const char* home = std::getenv("HOME");
        if (!home || !*home) return "";
        base = std::string(home) + "/.config";
    }
    return base + "/dashboard_visualizer/config.conf";
}

static void load_config_file(const std::string& path) {
    std::ifstream f(path);
    if (!f) return;
    std::string line;
    int lineno = 0;
    while (std::getline(f, line)) {
        lineno++;
        std::string s = trim(line);
        if (s.empty() || s[0] == '#' || s[0] == ';') continue;
        size_t eq = s.find('=');
        if (eq == std::string::npos) {
            fprintf(stderr, "config: %s:%d: no '=' — ignoring line\n", path.c_str(), lineno);
            continue;
        }
        std::string key = trim(s.substr(0, eq));
        std::string val = trim(s.substr(eq + 1));
        if (key.empty()) continue;
        auto as_f = [&] { return (float)std::atof(val.c_str()); };
        auto as_i = [&] { return std::atoi(val.c_str()); };
        auto as_b = [&] { return val == "1" || val == "true" || val == "yes" || val == "on"; };

        if      (key == "fps")                 Config::target_fps = as_i();
        else if (key == "idle_fps")             Config::idle_fps = as_i();
        else if (key == "idle_after_secs")      Config::idle_after_secs = as_f();
        else if (key == "render_scale")         Config::render_scale = as_f();
        else if (key == "viewport_size")        Config::viewport_size = as_i();
        else if (key == "droplet_zoom")         Config::droplet_zoom_override = as_f();
        else if (key == "width")                Config::window_w = as_i();
        else if (key == "height")               Config::window_h = as_i();
        else if (key == "dashboard")            Config::dashboard = as_b();
        else if (key == "fullscreen")           Config::fullscreen = as_b();
        else if (key == "location")             Config::location = val;
        else if (key == "font")                 Config::font_path = val;
        else if (key == "audio_device")         Config::audio_device = as_i();
        else if (key == "hud_pad")              Config::hud_pad = as_f();
        else if (key == "hud_panel_width")      Config::hud_panel_w = as_f();
        else if (key == "hud_text_scale")       Config::hud_text_scale = as_f();
        else if (key == "clock_text_scale")     Config::clock_text_scale = as_f();
        else if (key == "terminal_width_pct")   Config::terminal_w_pct = as_f();
        else if (key == "terminal_height_pct")  Config::terminal_h_pct = as_f();
        else if (key == "terminal_min_width")   Config::terminal_min_w = as_f();
        else if (key == "terminal_min_height")  Config::terminal_min_h = as_f();
        else if (key == "terminal_font_size")   Config::terminal_font_px = as_f();
        else fprintf(stderr, "config: %s:%d: unknown key '%s' — ignored\n", path.c_str(), lineno, key.c_str());
    }
    fprintf(stderr, "config: loaded %s\n", path.c_str());
}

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

static void draw_dashboard_hud(HudRenderer& hud, StatsCollector& stats,
                                int win_w, int win_h,
                                const std::string& top_emotion, bool have_audio) {
    StatsSnapshot s = stats.get();

    const float pad = HudLayout::pad();
    const float scale = Config::hud_text_scale;   // glyph pixel scale
    const float line_h = 7.0f * scale + 8.0f;
    const float panel_w = HudLayout::panel_w();
    const float panel_pad = 14.0f;

    const float fg_r = 0.85f, fg_g = 0.92f, fg_b = 1.0f;      // near-white text
    const float dim_r = 0.55f, dim_g = 0.62f, dim_b = 0.70f;  // dimmer labels
    const float bg_a = 0.35f;                                  // panel bg alpha

    hud.begin_frame();

    auto panel_bg = [&](float x, float y, float w, float h) {
        hud.rect(x, y, w, h, 0.02f, 0.02f, 0.035f, bg_a);
    };

    // --- Top-left: network + IPs ---
    {
        float x = pad, y = pad;
        float h = line_h * 4 + panel_pad * 2;
        panel_bg(x, y, panel_w, h);
        float tx = x + panel_pad, ty = y + panel_pad;
        hud.text("NETWORK", tx, ty, scale * 0.85f, dim_r, dim_g, dim_b, 1.0f);
        ty += line_h;
        hud.text("DOWN  " + fmt_kbps(s.down_kbps), tx, ty, scale, fg_r, fg_g, fg_b, 1.0f);
        ty += line_h;
        hud.text("UP    " + fmt_kbps(s.up_kbps), tx, ty, scale, fg_r, fg_g, fg_b, 1.0f);
        ty += line_h;
        hud.text("V4 " + s.ipv4, tx, ty, scale * 0.85f, dim_r, dim_g, dim_b, 1.0f);
        ty += line_h * 0.85f;
    }

    // --- Top-right: clock, date, location ---
    {
        float h = line_h * 3 + panel_pad * 2;
        float x = win_w - pad - panel_w, y = pad;
        panel_bg(x, y, panel_w, h);
        float ty = y + panel_pad;
        std::string clock_line = s.time_str;
        const float clock_scale = Config::clock_text_scale;
        float cw = HudRenderer::text_width(clock_line, clock_scale);
        hud.text(clock_line, x + panel_w - panel_pad - cw, ty, clock_scale, fg_r, fg_g, fg_b, 1.0f);
        ty += line_h * (clock_scale / scale);
        float dw = HudRenderer::text_width(s.date_str, scale);
        hud.text(s.date_str, x + panel_w - panel_pad - dw, ty, scale, fg_r, fg_g, fg_b, 1.0f);
        ty += line_h;
        std::string loc = s.location.empty() ? "SET DASH_LOCATION" : s.location;
        float lw = HudRenderer::text_width(loc, scale * 0.85f);
        hud.text(loc, x + panel_w - panel_pad - lw, ty, scale * 0.85f, dim_r, dim_g, dim_b, 1.0f);
    }

    // --- Bottom-left: system stats ---
    {
        float h = line_h * 5 + panel_pad * 2;
        float x = pad, y = win_h - pad - h;
        panel_bg(x, y, panel_w, h);
        float tx = x + panel_pad, ty = y + panel_pad;
        hud.text("SYSTEM", tx, ty, scale * 0.85f, dim_r, dim_g, dim_b, 1.0f);
        ty += line_h;
        hud.text("CPU   " + fmt_pct(s.cpu_pct), tx, ty, scale, fg_r, fg_g, fg_b, 1.0f);
        ty += line_h;
        hud.text("RAM   " + fmt_gb(s.ram_used_gb, s.ram_total_gb), tx, ty, scale, fg_r, fg_g, fg_b, 1.0f);
        ty += line_h;
        std::string gpu_line = (s.gpu_pct >= 0.0)
            ? ("GPU   " + fmt_pct(s.gpu_pct) + "  VRAM " + fmt_gb(s.vram_used_gb, s.vram_total_gb))
            : std::string("GPU   n/a");
        hud.text(gpu_line, tx, ty, scale, fg_r, fg_g, fg_b, 1.0f);
        ty += line_h;
        hud.text("DISK  " + fmt_gb(s.disk_used_gb, s.disk_total_gb), tx, ty, scale, fg_r, fg_g, fg_b, 1.0f);
    }

    // Bottom-right is owned by the embedded terminal panel now (drawn
    // separately, after this HUD pass, via EmbeddedTerminal::render()) —
    // nothing to draw here.
    if (!have_audio) {
        std::string msg = "NO AUDIO INPUT — SEE --list-devices";
        hud.text(msg, pad, win_h - pad - line_h, scale * 0.85f,
                 0.9f, 0.35f, 0.35f, 0.9f);
    }

    (void)top_emotion; // available for future HUD use; window title already shows it
    hud.end_frame_draw(win_w, win_h);
}

int main(int argc, char** argv) {
    // --- Config file (lowest-priority override, above the hardcoded
    // Config:: defaults but below any CLI flag below) ---
    // Resolution order for the path: explicit --config PATH > first
    // readable of $XDG_CONFIG_HOME/dashboard_visualizer/config.conf (or
    // ~/.config/... if XDG_CONFIG_HOME is unset) > ./dashboard.conf next
    // to wherever the binary was launched from. See
    // dashboard.conf.example for every key this understands.
    {
        std::string config_path;
        for (int i = 1; i + 1 < argc; i++) {
            if (std::string(argv[i]) == "--config") { config_path = argv[i + 1]; break; }
        }
        if (config_path.empty()) {
            std::string def = default_config_path();
            if (!def.empty() && file_readable(def)) config_path = def;
            else if (file_readable("./dashboard.conf")) config_path = "./dashboard.conf";
        }
        if (!config_path.empty()) {
            if (file_readable(config_path)) load_config_file(config_path);
            else fprintf(stderr, "config: '%s' not readable — skipping.\n", config_path.c_str());
        }
    }

    for (int i = 1; i < argc; i++) {
        std::string a = argv[i];
        auto next = [&](int& out) { if (i + 1 < argc) out = std::atoi(argv[++i]); };
        auto nextf = [&](float& out) { if (i + 1 < argc) out = (float)std::atof(argv[++i]); };
        if (a == "--width") next(Config::window_w);
        else if (a == "--height") next(Config::window_h);
        else if (a == "--scale") nextf(Config::render_scale);
        else if (a == "--fps") next(Config::target_fps);
        else if (a == "--idle-fps") next(Config::idle_fps);
        else if (a == "--device") next(Config::audio_device);
        else if (a == "--no-dashboard") Config::dashboard = false;
        else if (a == "--windowed") Config::fullscreen = false;
        else if (a == "--viewport-size") next(Config::viewport_size);
        else if (a == "--zoom") nextf(Config::droplet_zoom_override);
        else if (a == "--location") { if (i + 1 < argc) Config::location = argv[++i]; }
        else if (a == "--font") { if (i + 1 < argc) Config::font_path = argv[++i]; }
        else if (a == "--config") { i++; /* already consumed above */ }
        else if (a == "--hud-pad") nextf(Config::hud_pad);
        else if (a == "--hud-panel-width") nextf(Config::hud_panel_w);
        else if (a == "--hud-text-scale") nextf(Config::hud_text_scale);
        else if (a == "--clock-text-scale") nextf(Config::clock_text_scale);
        else if (a == "--terminal-width-pct") nextf(Config::terminal_w_pct);
        else if (a == "--terminal-height-pct") nextf(Config::terminal_h_pct);
        else if (a == "--terminal-min-width") nextf(Config::terminal_min_w);
        else if (a == "--terminal-min-height") nextf(Config::terminal_min_h);
        else if (a == "--terminal-font-size") nextf(Config::terminal_font_px);
        else if (a == "--list-devices") {
            Pa_Initialize();
            int n = Pa_GetDeviceCount();
            printf("Available audio input devices:\n\n");
            for (int d = 0; d < n; d++) {
                const PaDeviceInfo* info = Pa_GetDeviceInfo(d);
                if (info->maxInputChannels > 0)
                    printf("  [%d] %s (in=%d, rate=%.0f)\n", d, info->name, info->maxInputChannels, info->defaultSampleRate);
            }
            Pa_Terminate();
            return 0;
        } else if (a == "--help") {
            printf("Usage: %s [--width N] [--height N] [--scale 1.0] [--fps 25] "
                   "[--idle-fps 12] [--device N] [--list-devices]\n"
                   "          [--no-dashboard] [--windowed] [--viewport-size N] [--zoom F] [--location STR] [--font PATH]\n"
                   "          [--config PATH] [--hud-pad N] [--hud-panel-width N] [--hud-text-scale F]\n"
                   "          [--clock-text-scale F] [--terminal-width-pct F] [--terminal-height-pct F]\n"
                   "          [--terminal-min-width N] [--terminal-min-height N] [--terminal-font-size F]\n\n"
                   "Dashboard mode (default): fullscreen window, droplet confined to a\n"
                   "centered NxN square (--viewport-size, default 440), HUD panels in the\n"
                   "four corners, an embedded terminal panel bottom-right, stats/net/clock\n"
                   "polled at ~1Hz. Pass --no-dashboard for the plain windowed visualizer\n"
                   "with no HUD and no terminal.\n\n"
                   "--viewport-size shrinks/grows the on-screen box the droplet is\n"
                   "confined to (and therefore how many pixels get raymarched — smaller\n"
                   "box, less GPU cost). The camera automatically zooms in as the box\n"
                   "shrinks below its 620px reference size, so the droplet itself stays\n"
                   "roughly the same absolute on-screen size instead of shrinking along\n"
                   "with the box; --zoom overrides that automatic value manually (1.0 =\n"
                   "the shader's native framing, >1 = zoomed in further, <1 = zoomed out).\n\n"
                   "--scale controls internal raymarch resolution *within* the fixed\n"
                   "on-screen droplet square (--viewport-size) — it's a quality/sharpness\n"
                   "knob, not a box-size knob; the square's on-screen size never changes.\n"
                   "Defaults to 1.0 (full quality). For lower GPU/CPU use without a\n"
                   "quality trade-off, prefer --fps/--idle-fps or a smaller\n"
                   "--viewport-size instead.\n\n"
                   "--font PATH overrides the monospace font used by the terminal panel\n"
                   "(auto-detected via fontconfig/fc-match otherwise).\n\n"
                   "All of the above (plus more) can also be set in a config file instead\n"
                   "of passing flags every time — see dashboard.conf.example. Loaded from\n"
                   "--config PATH, else $XDG_CONFIG_HOME/dashboard_visualizer/config.conf\n"
                   "(or ~/.config/... ), else ./dashboard.conf. CLI flags always win over\n"
                   "the config file.\n", argv[0]);
            return 0;
        }
    }

    // Resolve location label: explicit --location > DASH_LOCATION env > blank.
    if (Config::location.empty()) {
        const char* env_loc = std::getenv("DASH_LOCATION");
        if (env_loc && *env_loc) Config::location = env_loc;
    }

    glfwSetErrorCallback(glfw_error_callback);
    if (!glfwInit()) { fprintf(stderr, "glfwInit failed\n"); return 1; }

    glfwWindowHint(GLFW_CONTEXT_VERSION_MAJOR, 3);
    glfwWindowHint(GLFW_CONTEXT_VERSION_MINOR, 3);
    glfwWindowHint(GLFW_OPENGL_PROFILE, GLFW_OPENGL_CORE_PROFILE);

    GLFWmonitor* monitor = nullptr;
    if (Config::dashboard && Config::fullscreen) {
        monitor = glfwGetPrimaryMonitor();
        if (monitor) {
            const GLFWvidmode* mode = glfwGetVideoMode(monitor);
            Config::window_w = mode->width;
            Config::window_h = mode->height;
        }
    }

    // Ask the driver to sync to vblank rather than free-running — avoids
    // burning GPU cycles rendering frames faster than the display can show.
    GLFWwindow* window = glfwCreateWindow(Config::window_w, Config::window_h,
                                           "3D Water Droplet — Music Visualizer", monitor, nullptr);
    if (!window) { fprintf(stderr, "glfwCreateWindow failed\n"); glfwTerminate(); return 1; }
    glfwMakeContextCurrent(window);
    glfwSwapInterval(1); // vsync on

    glewExperimental = GL_TRUE;
    GLenum glew_err = glewInit();
    // GLEW 2.2+ added a GLX-version probe (glXGetCurrentDisplay()) purely to
    // report a GLX version string. On some Mesa/driver setups that probe
    // returns null even though GLFW has already created and bound a
    // perfectly valid GL context — GLEW's own issue tracker notes this is
    // safe to ignore when a windowing library (GLFW here) owns context
    // creation, since the actual GL function pointers still load fine. Any
    // other glewInit failure is treated as real and fatal.
    if (glew_err != GLEW_OK && glew_err != GLEW_ERROR_NO_GLX_DISPLAY) {
        fprintf(stderr, "glewInit failed: %s\n", glewGetErrorString(glew_err));
        return 1;
    }
    if (glew_err == GLEW_ERROR_NO_GLX_DISPLAY) {
        fprintf(stderr, "Note: GLEW's GLX-version probe failed (harmless with GLFW); continuing.\n");
    }
    glGetError(); // glewInit can leave a spurious GL_INVALID_ENUM on some drivers

    // IMPORTANT: glfwCreateWindow's width/height are in *screen coordinates*,
    // not pixels. On any HiDPI/scaled display (very common on modern Linux
    // desktops) the actual framebuffer is larger — e.g. a "900x900" window
    // at 2x scaling has an 1800x1800 pixel framebuffer. Everything below
    // (the render target size, iResolution, glViewport) must use the real
    // framebuffer size or you silently render at a fraction of native
    // resolution and stretch it up — which looks exactly like blocky,
    // pixelated upscaling, not just softness. Query it now, before creating
    // anything sized from it.
    glfwGetFramebufferSize(window, &Config::window_w, &Config::window_h);

    // --- Audio ---
    AudioAnalyzer analyzer;
    bool have_audio = analyzer.start(Config::audio_device, Config::sample_rate, Config::block_size);
    if (!have_audio) {
        fprintf(stderr, "Audio capture unavailable — running in silent/time-only mode.\n");
        fprintf(stderr, "Run with --list-devices to see available inputs.\n");
    } else {
        printf("Audio capture started.\n");
        if (Config::audio_device < 0)
            printf("Using default input device. For system audio on Linux, route this\n"
                   "app to 'Monitor of <speakers>' in pavucontrol's Recording tab.\n");
    }

    // --- GL setup ---
    std::string frag_src = build_fragment_shader();
    GLuint main_program = link_program(VERTEX_SHADER, frag_src.c_str());
    GLuint blit_program  = link_program(VERTEX_SHADER, BLIT_FRAGMENT_SHADER);

    float vertices[] = { -1,-1,  1,-1,  -1,1,  1,1 };
    GLuint vao, vbo;
    glGenVertexArrays(1, &vao);
    glGenBuffers(1, &vbo);
    glBindVertexArray(vao);
    glBindBuffer(GL_ARRAY_BUFFER, vbo);
    glBufferData(GL_ARRAY_BUFFER, sizeof(vertices), vertices, GL_STATIC_DRAW);
    glEnableVertexAttribArray(0);
    glVertexAttribPointer(0, 2, GL_FLOAT, GL_FALSE, 0, nullptr);

    GLint loc_res   = glGetUniformLocation(main_program, "iResolution");
    GLint loc_time  = glGetUniformLocation(main_program, "iTime");
    GLint loc_vol   = glGetUniformLocation(main_program, "iVolume");
    GLint loc_bass  = glGetUniformLocation(main_program, "iBass");
    GLint loc_mid   = glGetUniformLocation(main_program, "iMid");
    GLint loc_high  = glGetUniformLocation(main_program, "iHigh");
    GLint loc_beat  = glGetUniformLocation(main_program, "iBeat");
    GLint loc_huea  = glGetUniformLocation(main_program, "iHueA");
    GLint loc_hueb  = glGetUniformLocation(main_program, "iHueB");
    GLint loc_vp_origin = glGetUniformLocation(main_program, "uViewportOrigin");
    GLint loc_zoom  = glGetUniformLocation(main_program, "uDropletZoom");

    GLint blit_loc_res = glGetUniformLocation(blit_program, "iResolution");
    GLint blit_loc_tex = glGetUniformLocation(blit_program, "uTex");
    GLint blit_loc_texsize = glGetUniformLocation(blit_program, "uTexSize");
    GLint blit_loc_vp_origin = glGetUniformLocation(blit_program, "uViewportOrigin");

    // In dashboard mode the droplet only ever occupies a fixed centered
    // square (Config::viewport_size), never the full window/monitor — this
    // is what keeps GPU cost tied to the viewport size, not desktop
    // resolution. In plain (--no-dashboard) mode the droplet fills the
    // whole window, matching the original behavior.
    auto viewport_base_size = [&]() -> int {
        if (!Config::dashboard) return std::min(Config::window_w, Config::window_h);
        int vp = Config::viewport_size;
        vp = std::min(vp, std::min(Config::window_w, Config::window_h) - 40);
        return std::max(64, vp);
    };
    int droplet_w = Config::dashboard ? viewport_base_size() : Config::window_w;
    int droplet_h = Config::dashboard ? viewport_base_size() : Config::window_h;

    // Camera zoom that compensates for a shrunk viewport_size so the
    // droplet's absolute on-screen size stays roughly constant even as the
    // box around it gets smaller, instead of shrinking along with it — see
    // uDropletZoom in the fragment shader for where this is actually
    // applied. Only meaningful in dashboard mode, where viewport_size is a
    // deliberately-constrained box; --no-dashboard always fills the whole
    // window at native framing (zoom 1.0).
    auto compute_zoom = [&]() -> float {
        if (Config::droplet_zoom_override > 0.0f) return Config::droplet_zoom_override;
        if (!Config::dashboard) return 1.0f;
        return Config::droplet_zoom_reference / (float)std::max(1, droplet_w);
    };
    float droplet_zoom = compute_zoom();

    // At render_scale == 1.0 the offscreen target + bicubic blit is pure
    // overhead (same resolution as the droplet viewport). Draw the raymarch
    // straight to the backbuffer (scissored to the viewport rect) instead.
    // If scale < 1, keep the FBO path for upscale.
    const bool direct = (Config::render_scale >= 0.999f);
    RenderTarget rt;
    int fb_w = std::max(1, (int)(droplet_w * Config::render_scale));
    int fb_h = std::max(1, (int)(droplet_h * Config::render_scale));
    if (!direct) rt.create(fb_w, fb_h);

    // --- HUD + stats (dashboard mode only) ---
    HudRenderer hud;
    StatsCollector stats;
    if (Config::dashboard) {
        hud.init();
        stats.start(Config::location);
    }

    // --- Embedded terminal (dashboard mode only) ---
    // A real PTY + shell + libvterm VT100 parser, rendered as part of this
    // same GL window — not a second OS-level window. See terminal.h.
    EmbeddedTerminal terminal;
    bool terminal_ok = false;
    if (Config::dashboard) {
        float tx, ty, tw, th;
        HudLayout::terminal_rect(Config::window_w, Config::window_h, tx, ty, tw, th);
        std::string chosen_font = !Config::font_path.empty() ? Config::font_path : find_monospace_font();
        if (!Config::font_path.empty() && !file_readable(chosen_font)) {
            fprintf(stderr, "terminal: --font '%s' is not readable — falling back to auto-detection.\n",
                    chosen_font.c_str());
            chosen_font = find_monospace_font();
        }
        if (chosen_font.empty()) {
            fprintf(stderr, "terminal: no monospace font found via fontconfig or the usual "
                             "hardcoded paths — embedded terminal panel disabled.\n"
                             "          Install one, e.g.: sudo apt-get install fonts-dejavu-core\n"
                             "          (or, on non-Debian systems, whatever provides fc-match/a monospace TTF).\n");
        } else {
            terminal_ok = terminal.init(chosen_font.c_str(), (int)tw, (int)th, Config::terminal_font_px);
            if (terminal_ok) {
                terminal.set_panel(tx, ty, tw, th);
                terminal.set_screen_size(Config::window_w, Config::window_h);
                printf("Terminal font: %s\n", chosen_font.c_str());
            } else {
                fprintf(stderr, "terminal: failed to start (PTY/shell spawn error) — "
                                 "embedded terminal panel disabled.\n");
            }
        }
    }

    double start_time = glfwGetTime();
    double last_active_time = start_time;
    double last_frame_time = start_time;
    double last_caption_update = 0.0;

    // --- GLFW input plumbing for the embedded terminal ---
    // Click inside the terminal panel to focus it (keystrokes go to the
    // shell); Esc or a click outside unfocuses it (keystrokes go back to
    // being the dashboard's own shortcuts, i.e. Esc-to-quit). This mirrors
    // how a normal windowed app's text field focus behaves, just within
    // one GL window instead of across OS windows.
    struct InputState {
        EmbeddedTerminal* terminal;
        bool terminal_ok;
        bool dashboard;
    };
    InputState input_state{ &terminal, terminal_ok, Config::dashboard };
    glfwSetWindowUserPointer(window, &input_state);

    glfwSetCharCallback(window, [](GLFWwindow* w, unsigned int codepoint) {
        auto* is = static_cast<InputState*>(glfwGetWindowUserPointer(w));
        if (is->dashboard && is->terminal_ok && is->terminal->focused()) {
            is->terminal->feed_char(codepoint);
        }
    });
    glfwSetKeyCallback(window, [](GLFWwindow* w, int key, int /*scancode*/, int action, int mods) {
        auto* is = static_cast<InputState*>(glfwGetWindowUserPointer(w));
        if (action != GLFW_PRESS && action != GLFW_REPEAT) return;
#ifdef DASH_DEBUG_INPUT
        fprintf(stderr, "[dbg] key callback: key=%d action=%d terminal_focused=%d\n",
                key, action, (is->dashboard && is->terminal_ok) ? is->terminal->focused() : -1);
#endif
        bool terminal_focused = is->dashboard && is->terminal_ok && is->terminal->focused();
        if (key == GLFW_KEY_ESCAPE) {
            // Handled entirely here rather than split with a per-frame
            // glfwGetKey() poll: a poll can miss a press+release that both
            // land between two frames (real risk at the low idle FPS this
            // dashboard intentionally runs at when audio is quiet). Esc
            // always does exactly one of: unfocus the terminal, or quit.
            if (terminal_focused) {
                is->terminal->set_focused(false);
            } else if (action == GLFW_PRESS) {
                glfwSetWindowShouldClose(w, true);
            }
            return;
        }
        if (terminal_focused) {
            is->terminal->feed_key(key, mods);
        }
        // When unfocused (or terminal unavailable), Esc falls through to
        // the per-frame glfwGetKey() poll below, which quits the app —
        // unchanged from before the terminal existed.
    });
    glfwSetMouseButtonCallback(window, [](GLFWwindow* w, int button, int action, int /*mods*/) {
        if (button != GLFW_MOUSE_BUTTON_LEFT || action != GLFW_PRESS) return;
        auto* is = static_cast<InputState*>(glfwGetWindowUserPointer(w));
        if (!is->dashboard || !is->terminal_ok) return;
        double mx, my;
        glfwGetCursorPos(w, &mx, &my);
        is->terminal->set_focused(is->terminal->contains(mx, my));
    });

    printf("Visualizer running. Press ESC or close window to quit.\n");
    printf("Droplet viewport: %dx%d, internal render %dx%d (scale %.2f) [%s]\n",
           droplet_w, droplet_h, fb_w, fb_h, Config::render_scale,
           direct ? "direct backbuffer" : "FBO + blit");
    if (Config::dashboard)
        printf("Dashboard mode: window %dx%d, HUD panels active, stats @ 1Hz.\n",
               Config::window_w, Config::window_h);

    while (!glfwWindowShouldClose(window)) {
        glfwPollEvents();

        int win_w, win_h;
        glfwGetFramebufferSize(window, &win_w, &win_h);
        if (win_w != Config::window_w || win_h != Config::window_h) {
            Config::window_w = win_w; Config::window_h = win_h;
            droplet_w = Config::dashboard ? viewport_base_size() : win_w;
            droplet_h = Config::dashboard ? viewport_base_size() : win_h;
            droplet_zoom = compute_zoom(); // depends on droplet_w, which may have
                                            // just changed (e.g. window shrank
                                            // below viewport_size + margin)
            fb_w = std::max(1, (int)(droplet_w * Config::render_scale));
            fb_h = std::max(1, (int)(droplet_h * Config::render_scale));
            if (!direct) rt.create(fb_w, fb_h);

            if (Config::dashboard && terminal_ok) {
                float tx, ty, tw, th;
                HudLayout::terminal_rect(Config::window_w, Config::window_h, tx, ty, tw, th);
                terminal.set_panel(tx, ty, tw, th);
                terminal.set_screen_size(Config::window_w, Config::window_h);
                terminal.resize_panel((int)tw, (int)th); // re-flows the PTY/vterm grid to the new cell count
            }
        }

        // Center-square origin (bottom-left, GL convention) for the droplet
        // viewport. Only meaningful in dashboard mode; equals (0,0) full-
        // window otherwise.
        int vp_x = Config::dashboard ? (Config::window_w - droplet_w) / 2 : 0;
        int vp_y = Config::dashboard ? (Config::window_h - droplet_h) / 2 : 0;
#ifdef DASH_DEBUG_VIEWPORT
        {
            static double last_dbg = 0.0;
            double t = glfwGetTime();
            if (t - last_dbg > 1.0) {
                fprintf(stderr, "[dbg] window=%dx%d droplet=%dx%d vp=(%d,%d) win_w/h(query)=%d/%d\n",
                        Config::window_w, Config::window_h, droplet_w, droplet_h, vp_x, vp_y, win_w, win_h);
                last_dbg = t;
            }
        }
#endif

        float vol = 0, bass = 0, mid = 0, high = 0, beat = 0, hueA = 0.483f, hueB = 0.417f;
        bool active = false;
        if (have_audio) {
            active = analyzer.update();
            vol  = std::clamp(analyzer.volume.load(), 0.0f, 1.0f);
            bass = std::clamp(analyzer.bass.load(), 0.0f, 1.0f);
            mid  = std::clamp(analyzer.mid.load(), 0.0f, 1.0f);
            high = std::clamp(analyzer.high.load(), 0.0f, 1.0f);
            beat = std::clamp(analyzer.beat.load(), 0.0f, 0.9f);
            hueA = analyzer.hueA;
            hueB = analyzer.hueB;
        }

        double now = glfwGetTime();
        if (active) last_active_time = now;
        bool idle = have_audio && (now - last_active_time > Config::idle_after_secs);

        // Frame-rate throttle: skip rendering entirely if we're ahead of the
        // target interval. This is the CPU/GPU-saving idle behavior — the
        // wallpaper effectively does nothing between frames.
        int fps_cap = idle ? Config::idle_fps : Config::target_fps;
        double min_interval = 1.0 / std::max(1, fps_cap);
        if (now - last_frame_time < min_interval) {
            double sleep_s = min_interval - (now - last_frame_time);
            if (sleep_s > 0.001) {
                struct timespec ts{ (time_t)sleep_s, (long)((sleep_s - (time_t)sleep_s) * 1e9) };
                nanosleep(&ts, nullptr);
            }
            continue;
        }
        last_frame_time = now;

        double current_time = now - start_time;

        // Clear the *whole* window to black once per frame. Cheap (a single
        // clear over the full backbuffer, no shading), and gives us flat
        // black panels around the droplet/HUD for free — the expensive
        // raymarch pass below never touches these pixels because it's
        // scissored to the center square.
        glBindFramebuffer(GL_FRAMEBUFFER, 0);
        glDisable(GL_SCISSOR_TEST);
        glViewport(0, 0, Config::window_w, Config::window_h);
        glClearColor(0.0f, 0.0f, 0.0f, 1.0f);
        glClear(GL_COLOR_BUFFER_BIT);

        // Raymarch pass. At scale==1 draw straight to the window (no FBO,
        // no bicubic blit), scissored to the centered droplet square so
        // empty space around it never pays raymarch cost. At scale<1 keep
        // the offscreen + upscale path, which is already sized to the
        // droplet viewport (fb_w/fb_h), not the full window.
        if (direct) {
            glBindFramebuffer(GL_FRAMEBUFFER, 0);
            if (Config::dashboard) {
                glEnable(GL_SCISSOR_TEST);
                glScissor(vp_x, vp_y, droplet_w, droplet_h);
            }
            glViewport(vp_x, vp_y, droplet_w, droplet_h);
            glUseProgram(main_program);
            glUniform2f(loc_res, (float)droplet_w, (float)droplet_h);
            glUniform2f(loc_vp_origin, (float)vp_x, (float)vp_y);
        } else {
            glBindFramebuffer(GL_FRAMEBUFFER, rt.fbo);
            glDisable(GL_SCISSOR_TEST); // FBO is already exactly the droplet size
            glViewport(0, 0, rt.w, rt.h);
            glUseProgram(main_program);
            glUniform2f(loc_res, (float)rt.w, (float)rt.h);
            glUniform2f(loc_vp_origin, 0.0f, 0.0f); // FBO viewport always starts at its own origin
        }
        glUniform1f(loc_time, (float)current_time);
        glUniform1f(loc_zoom, droplet_zoom);
        glUniform1f(loc_vol, vol);
        glUniform1f(loc_bass, bass);
        glUniform1f(loc_mid, mid);
        glUniform1f(loc_high, high);
        glUniform1f(loc_beat, beat);
        glUniform1f(loc_huea, hueA);
        glUniform1f(loc_hueb, hueB);
        glBindVertexArray(vao);
        glDrawArrays(GL_TRIANGLE_STRIP, 0, 4);
        glDisable(GL_SCISSOR_TEST);

        if (!direct) {
            glBindFramebuffer(GL_FRAMEBUFFER, 0);
            if (Config::dashboard) {
                glEnable(GL_SCISSOR_TEST);
                glScissor(vp_x, vp_y, droplet_w, droplet_h);
            }
            glViewport(vp_x, vp_y, droplet_w, droplet_h);
            glUseProgram(blit_program);
            glUniform2f(blit_loc_res, (float)droplet_w, (float)droplet_h);
            glUniform2f(blit_loc_texsize, (float)rt.w, (float)rt.h);
            glUniform2f(blit_loc_vp_origin, (float)vp_x, (float)vp_y);
            glActiveTexture(GL_TEXTURE0);
            glBindTexture(GL_TEXTURE_2D, rt.tex);
            glUniform1i(blit_loc_tex, 0);
            glDrawArrays(GL_TRIANGLE_STRIP, 0, 4);
            glDisable(GL_SCISSOR_TEST);
        }

        // --- HUD overlay (dashboard mode only) ---
        // Panels + text are drawn as flat 2D geometry over the full window,
        // via a tiny separate shader (see hud.h). This never touches the
        // raymarch viewport's cost — it's a handful of quads.
        if (Config::dashboard) {
            glViewport(0, 0, Config::window_w, Config::window_h);
            draw_dashboard_hud(hud, stats, Config::window_w, Config::window_h,
                                analyzer.top_emotion, have_audio);
        }

        // --- Embedded terminal (dashboard mode only) ---
        // Pull whatever the shell has printed since last frame (cheap,
        // non-blocking) and draw the resulting character grid. If the
        // shell process has exited (e.g. the user typed `exit`), disable
        // the panel rather than continuing to poll a dead PTY.
        if (Config::dashboard && terminal_ok) {
            if (terminal.child_alive()) {
                terminal.pump_pty();
                glViewport(0, 0, Config::window_w, Config::window_h);
                terminal.render();
            } else {
                terminal.destroy();
                terminal_ok = false;
                input_state.terminal_ok = false;
                fprintf(stderr, "terminal: shell exited — embedded terminal panel closed.\n");
            }
        }

        if (have_audio && current_time - last_caption_update > 0.5) {
            std::string title = "3D Water Droplet — " + analyzer.top_emotion;
            glfwSetWindowTitle(window, title.c_str());
            last_caption_update = current_time;
        }

        glfwSwapBuffers(window);
    }

    if (Config::dashboard && terminal_ok) terminal.destroy();

    if (Config::dashboard) { stats.stop(); hud.destroy(); }

    if (!direct) rt.destroy();
    if (have_audio) analyzer.stop();
    glfwDestroyWindow(window);
    glfwTerminate();
    return 0;
}