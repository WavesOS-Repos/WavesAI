// ---------------------------------------------------------------------------
// stats.h — system/network/time stats for the dashboard HUD.
//
// Everything here runs on its own background thread and polls at ~1 Hz
// (StatsCollector::kPollIntervalSec). The render loop only ever reads the
// already-computed, mutex-protected snapshot — it never touches /proc,
// /sys, or spawns a process itself. This keeps the 25-30fps visualizer
// loop free of blocking I/O.
// ---------------------------------------------------------------------------
#pragma once

#include <atomic>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <arpa/inet.h>
#include <dirent.h>
#include <dlfcn.h>
#include <ifaddrs.h>
#include <net/if.h>
#include <netinet/in.h>
#include <fstream>
#include <mutex>
#include <sstream>
#include <string>
#include <sys/statvfs.h>
#include <thread>
#include <vector>

struct StatsSnapshot {
    // Network
    double down_kbps = 0.0;
    double up_kbps   = 0.0;
    std::string ipv4;
    std::string ipv6;

    // Time / date (formatted, localtime)
    std::string time_str;   // e.g. "14:07:32"
    std::string date_str;   // e.g. "Mon 17 Aug 2026"

    // System
    double cpu_pct = 0.0;
    double ram_used_gb = 0.0, ram_total_gb = 0.0;
    double gpu_pct = -1.0;         // -1 => n/a (no nvidia-smi)
    double vram_used_gb = -1.0, vram_total_gb = -1.0;
    double disk_used_gb = 0.0, disk_total_gb = 0.0;

    std::string location; // from DASH_LOCATION or config, static
};

// ---------------------------------------------------------------------------
// Minimal NVML binding via dlopen (libnvidia-ml.so.1 ships with the NVIDIA
// driver). Reading GPU/VRAM through it is a couple of in-process calls —
// no fork/exec of nvidia-smi every second. No link-time dependency: if the
// library isn't there we fall back to nvidia-smi at a much lower rate.
// ---------------------------------------------------------------------------
struct NvmlLite {
    struct Util { unsigned int gpu, memory; };
    struct Mem  { unsigned long long total, free, used; };
    using InitFn   = int (*)();
    using HandleFn = int (*)(unsigned int, void**);
    using UtilFn   = int (*)(void*, Util*);
    using MemFn    = int (*)(void*, Mem*);
    using ShutFn   = int (*)();

    void* lib = nullptr; void* dev = nullptr;
    UtilFn util_fn = nullptr; MemFn mem_fn = nullptr; ShutFn shut_fn = nullptr;

    bool open() {
        lib = dlopen("libnvidia-ml.so.1", RTLD_NOW);
        if (!lib) return false;
        auto init  = (InitFn)dlsym(lib, "nvmlInit_v2");
        auto hnd   = (HandleFn)dlsym(lib, "nvmlDeviceGetHandleByIndex_v2");
        util_fn    = (UtilFn)dlsym(lib, "nvmlDeviceGetUtilizationRates");
        mem_fn     = (MemFn)dlsym(lib, "nvmlDeviceGetMemoryInfo");
        shut_fn    = (ShutFn)dlsym(lib, "nvmlShutdown");
        if (!init || !hnd || !util_fn || !mem_fn || init() != 0 || hnd(0, &dev) != 0) { close(); return false; }
        return true;
    }
    bool read(double& gpu_pct, double& used_gb, double& total_gb) {
        if (!lib) return false;
        Util u{}; Mem m{};
        if (util_fn(dev, &u) != 0 || mem_fn(dev, &m) != 0) return false;
        gpu_pct  = (double)u.gpu;
        used_gb  = (double)m.used  / (1024.0 * 1024.0 * 1024.0);
        total_gb = (double)m.total / (1024.0 * 1024.0 * 1024.0);
        return true;
    }
    void close() {
        if (lib) { if (shut_fn && dev) shut_fn(); dlclose(lib); }
        lib = nullptr; dev = nullptr;
    }
};

class StatsCollector {
public:
    static constexpr double kPollIntervalSec = 1.0;

    void start(std::string location) {
        location_ = std::move(location);
        has_nvml_ = nvml_.open();
        has_nvidia_smi_ = !has_nvml_ && check_nvidia_smi();   // slow fallback only
        running_ = true;
        thread_ = std::thread([this] { loop(); });
    }

    void stop() {
        running_ = false;
        if (thread_.joinable()) thread_.join();
        nvml_.close();
    }

    StatsSnapshot get() const {
        std::lock_guard<std::mutex> lk(mtx_);
        return snap_;
    }

private:
    void loop() {
        read_net_counters(prev_rx_, prev_tx_);
        read_cpu_times(prev_idle_, prev_total_);
        auto last = std::chrono::steady_clock::now();

        while (running_) {
            std::this_thread::sleep_for(std::chrono::milliseconds(200));
            auto now = std::chrono::steady_clock::now();
            double elapsed = std::chrono::duration<double>(now - last).count();
            if (elapsed < kPollIntervalSec) continue;
            last = now;

            StatsSnapshot s;
            s.location = location_;

            // --- time/date ---
            std::time_t t = std::time(nullptr);
            std::tm tmv{};
            localtime_r(&t, &tmv);
            char tbuf[32], dbuf[64];
            std::strftime(tbuf, sizeof(tbuf), "%H:%M:%S", &tmv);
            std::strftime(dbuf, sizeof(dbuf), "%a %d %b %Y", &tmv);
            s.time_str = tbuf;
            s.date_str = dbuf;

            // --- network throughput ---
            uint64_t rx = 0, tx = 0;
            read_net_counters(rx, tx);
            double dbytes_rx = (double)(rx - prev_rx_);
            double dbytes_tx = (double)(tx - prev_tx_);
            prev_rx_ = rx; prev_tx_ = tx;
            if (elapsed > 0.001) {
                s.down_kbps = (dbytes_rx / 1024.0) * 8.0 / elapsed; // kilobits/s
                s.up_kbps   = (dbytes_tx / 1024.0) * 8.0 / elapsed;
            }

            // --- IP addresses (getifaddrs, refreshed every 10 s: they rarely change) ---
            if (ip_age_ <= 0.0) { read_ips(ip4_, ip6_); ip_age_ = 10.0; }
            ip_age_ -= elapsed;
            s.ipv4 = ip4_; s.ipv6 = ip6_;

            // --- CPU % (delta of /proc/stat aggregate) ---
            uint64_t idle = 0, total = 0;
            read_cpu_times(idle, total);
            uint64_t didle = idle - prev_idle_;
            uint64_t dtotal = total - prev_total_;
            prev_idle_ = idle; prev_total_ = total;
            s.cpu_pct = (dtotal > 0) ? (100.0 * (1.0 - (double)didle / (double)dtotal)) : 0.0;

            // --- RAM ---
            read_mem(s.ram_used_gb, s.ram_total_gb);

            // --- Disk (root filesystem) ---
            read_disk("/", s.disk_used_gb, s.disk_total_gb);

            // --- GPU / VRAM via nvidia-smi, else n/a ---
            if (has_nvml_) {
                if (!nvml_.read(s.gpu_pct, s.vram_used_gb, s.vram_total_gb)) {
                    s.gpu_pct = -1.0; s.vram_used_gb = s.vram_total_gb = -1.0;
                }
            } else if (has_nvidia_smi_) {                         // fallback: fork nvidia-smi every 3 s
                if (smi_age_ <= 0.0) { read_gpu(smi_gpu_, smi_used_, smi_total_); smi_age_ = 3.0; }
                smi_age_ -= elapsed;
                s.gpu_pct = smi_gpu_; s.vram_used_gb = smi_used_; s.vram_total_gb = smi_total_;
            }

            {
                std::lock_guard<std::mutex> lk(mtx_);
                snap_ = s;
            }
        }
    }

    static bool check_nvidia_smi() {
        return std::system("command -v nvidia-smi >/dev/null 2>&1") == 0;
    }

    // Sum of rx/tx bytes across all non-loopback interfaces.
    static void read_net_counters(uint64_t& rx, uint64_t& tx) {
        rx = tx = 0;
        std::ifstream f("/proc/net/dev");
        if (!f) return;
        std::string line;
        std::getline(f, line); // header 1
        std::getline(f, line); // header 2
        while (std::getline(f, line)) {
            size_t colon = line.find(':');
            if (colon == std::string::npos) continue;
            std::string iface = line.substr(0, colon);
            iface.erase(0, iface.find_first_not_of(' '));
            if (iface == "lo") continue;
            std::istringstream iss(line.substr(colon + 1));
            uint64_t r_bytes, r_packets, r_errs, r_drop, r_fifo, r_frame, r_comp, r_mcast;
            uint64_t t_bytes;
            iss >> r_bytes >> r_packets >> r_errs >> r_drop >> r_fifo >> r_frame >> r_comp >> r_mcast >> t_bytes;
            if (iss) { rx += r_bytes; tx += t_bytes; }
        }
    }

    // First global (non-loopback, non-link-local) IPv4 / IPv6 address.
    static void read_ips(std::string& v4, std::string& v6) {
        v4.clear(); v6.clear();
        struct ifaddrs* ifa = nullptr;
        if (getifaddrs(&ifa) == 0) {
            for (struct ifaddrs* p = ifa; p; p = p->ifa_next) {
                if (!p->ifa_addr || !(p->ifa_flags & IFF_UP) || (p->ifa_flags & IFF_LOOPBACK)) continue;
                char buf[INET6_ADDRSTRLEN] = {0};
                if (p->ifa_addr->sa_family == AF_INET && v4.empty()) {
                    auto* a = (struct sockaddr_in*)p->ifa_addr;
                    if (inet_ntop(AF_INET, &a->sin_addr, buf, sizeof(buf)) &&
                        std::strncmp(buf, "169.254.", 8) != 0) v4 = buf;
                } else if (p->ifa_addr->sa_family == AF_INET6 && v6.empty()) {
                    auto* a = (struct sockaddr_in6*)p->ifa_addr;
                    if (!IN6_IS_ADDR_LINKLOCAL(&a->sin6_addr) &&
                        inet_ntop(AF_INET6, &a->sin6_addr, buf, sizeof(buf))) v6 = buf;
                }
            }
            freeifaddrs(ifa);
        }
        if (v4.empty()) v4 = "n/a";
        if (v6.empty()) v6 = "n/a";
    }

    static void read_cpu_times(uint64_t& idle, uint64_t& total) {
        idle = total = 0;
        std::ifstream f("/proc/stat");
        if (!f) return;
        std::string cpu_label;
        uint64_t user, nice, system, idle_t, iowait, irq, softirq, steal;
        f >> cpu_label >> user >> nice >> system >> idle_t >> iowait >> irq >> softirq >> steal;
        if (cpu_label != "cpu") return;
        idle = idle_t + iowait;
        total = user + nice + system + idle_t + iowait + irq + softirq + steal;
    }

    static void read_mem(double& used_gb, double& total_gb) {
        used_gb = total_gb = 0.0;
        std::ifstream f("/proc/meminfo");
        if (!f) return;
        std::string key; double val; std::string unit;
        double mem_total = 0, mem_avail = 0;
        std::string line;
        while (std::getline(f, line)) {
            std::istringstream iss(line);
            iss >> key >> val >> unit;
            if (key == "MemTotal:") mem_total = val;
            else if (key == "MemAvailable:") mem_avail = val;
        }
        total_gb = mem_total / (1024.0 * 1024.0);
        used_gb  = (mem_total - mem_avail) / (1024.0 * 1024.0);
    }

    static void read_disk(const char* path, double& used_gb, double& total_gb) {
        struct statvfs vfs{};
        if (statvfs(path, &vfs) != 0) { used_gb = total_gb = 0.0; return; }
        double total = (double)vfs.f_blocks * vfs.f_frsize;
        double free_ = (double)vfs.f_bfree  * vfs.f_frsize;
        total_gb = total / (1024.0*1024.0*1024.0);
        used_gb  = (total - free_) / (1024.0*1024.0*1024.0);
    }

    static void read_gpu(double& gpu_pct, double& vram_used_gb, double& vram_total_gb) {
        gpu_pct = -1.0; vram_used_gb = vram_total_gb = -1.0;
        FILE* p = popen(
            "nvidia-smi --query-gpu=utilization.gpu,memory.used,memory.total "
            "--format=csv,noheader,nounits 2>/dev/null | head -n1", "r");
        if (!p) return;
        char buf[256];
        if (fgets(buf, sizeof(buf), p)) {
            double util = -1, mem_used = -1, mem_total = -1;
            if (std::sscanf(buf, "%lf, %lf, %lf", &util, &mem_used, &mem_total) == 3 ||
                std::sscanf(buf, "%lf,%lf,%lf", &util, &mem_used, &mem_total) == 3) {
                gpu_pct = util;
                vram_used_gb = mem_used / 1024.0;   // MiB -> GiB
                vram_total_gb = mem_total / 1024.0;
            }
        }
        pclose(p);
    }

    std::string location_;
    bool has_nvidia_smi_ = false, has_nvml_ = false;
    NvmlLite nvml_;
    std::string ip4_ = "n/a", ip6_ = "n/a";
    double ip_age_ = 0.0, smi_age_ = 0.0;
    double smi_gpu_ = -1.0, smi_used_ = -1.0, smi_total_ = -1.0;
    std::thread thread_;
    std::atomic<bool> running_{false};
    mutable std::mutex mtx_;
    StatsSnapshot snap_;
    uint64_t prev_rx_ = 0, prev_tx_ = 0;
    uint64_t prev_idle_ = 0, prev_total_ = 0;
};
