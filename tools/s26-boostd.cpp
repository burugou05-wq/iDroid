// SPDX-License-Identifier: GPL-3.0-or-later

// Root companion daemon for Galaxy S26 (SM8850 / Adreno 840) when running iDroid:
// - While dev.idroid.panel/.MainActivity is foreground and awake:
//   * Sets low-latency GPU wake/idle levels and CPU min clocks
//   * Locks the task (blocks top status bar / quick panel pull-down)
//   * Switches nav bar overlay to Samsung gestural no-hint (hides 3-button bar)
// - Restores all sysfs values, task lock, and 3-button nav bar on:
//   * Simultaneous Vol-Up + Vol-Down long-press (>= 800 ms) -> goes Home
//   * Leaving foreground, screen off, or SIGTERM/SIGINT

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/input.h>
#include <poll.h>
#include <signal.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#include <atomic>
#include <string>
#include <thread>
#include <vector>

namespace {

constexpr const char* kLogPath = "/data/adb/idroid-opt/s26-boostd.log";
constexpr const char* kPidPath = "/data/adb/idroid-opt/s26-boostd.pid";

constexpr const char* kSysDefaultPwr = "/sys/class/kgsl/kgsl-3d0/default_pwrlevel";
constexpr const char* kSysIdleTimer = "/sys/class/kgsl/kgsl-3d0/idle_timer";
constexpr const char* kSysCpu0Min = "/sys/devices/system/cpu/cpufreq/policy0/scaling_min_freq";
constexpr const char* kSysCpu6Min = "/sys/devices/system/cpu/cpufreq/policy6/scaling_min_freq";
constexpr const char* kSysCpu0HwMin = "/sys/devices/system/cpu/cpufreq/policy0/cpuinfo_min_freq";
constexpr const char* kSysCpu6HwMin = "/sys/devices/system/cpu/cpufreq/policy6/cpuinfo_min_freq";

constexpr const char* kBoostDefaultPwr = "8";      // 646 MHz on Adreno 840v2
constexpr const char* kBoostIdleTimer = "500";   // 500 ms before GPU nap
constexpr const char* kBoostCpu0Min = "1555200"; // 1.56 GHz
constexpr const char* kBoostCpu6Min = "1747200"; // 1.75 GHz

constexpr const char* kOverlayHideNav = "com.android.internal.systemui.navbar.gestural";
constexpr const char* kOverlayThreeBtn = "com.android.internal.systemui.navbar.threebutton";

constexpr int64_t kLongPressNs = 800LL * 1000 * 1000;
constexpr int64_t kExitCooldownNs = 3000LL * 1000 * 1000;

FILE* g_log = nullptr;
int g_wake_pipe[2] = {-1, -1};
std::atomic<bool> g_active{false};
std::atomic<bool> g_exit_requested{false};
std::atomic<bool> g_stop{false};

int64_t now_ns() {
  struct timespec ts;
  clock_gettime(CLOCK_MONOTONIC, &ts);
  return static_cast<int64_t>(ts.tv_sec) * 1000000000LL + ts.tv_nsec;
}

void logf(const char* fmt, ...) {
  if (!g_log) return;
  struct timespec ts;
  clock_gettime(CLOCK_REALTIME, &ts);
  struct tm tm;
  localtime_r(&ts.tv_sec, &tm);
  fprintf(g_log, "%02d:%02d:%02d.%03ld ", tm.tm_hour, tm.tm_min, tm.tm_sec, ts.tv_nsec / 1000000);
  va_list ap;
  va_start(ap, fmt);
  vfprintf(g_log, fmt, ap);
  va_end(ap);
  fputc('\n', g_log);
  fflush(g_log);
}

void wake_main() {
  if (g_wake_pipe[1] >= 0) {
    char b = 1;
    ssize_t r = write(g_wake_pipe[1], &b, 1);
    (void)r;
  }
}

void on_signal(int) {
  g_stop.store(true, std::memory_order_release);
  wake_main();
}

bool read_sysfs(const char* path, std::string& out) {
  int fd = open(path, O_RDONLY | O_CLOEXEC);
  if (fd < 0) return false;
  char buf[128];
  ssize_t n = read(fd, buf, sizeof(buf) - 1);
  close(fd);
  if (n <= 0) return false;
  buf[n] = '\0';
  while (n > 0 && (buf[n - 1] == '\n' || buf[n - 1] == '\r' || buf[n - 1] == ' ')) buf[--n] = '\0';
  out.assign(buf, static_cast<size_t>(n));
  return !out.empty();
}

bool write_sysfs(const char* path, const char* val) {
  int fd = open(path, O_WRONLY | O_CLOEXEC);
  if (fd < 0) {
    logf("sysfs open failed %s: %s", path, strerror(errno));
    return false;
  }
  size_t len = strlen(val);
  ssize_t n = write(fd, val, len);
  int saved = errno;
  close(fd);
  if (n != static_cast<ssize_t>(len)) {
    logf("sysfs write failed %s=%s: %s", path, val, strerror(saved));
    return false;
  }
  return true;
}

struct SavedSysfs {
  std::string default_pwr;
  std::string idle_timer;
  std::string cpu0_min;
  std::string cpu6_min;
  bool has_default_pwr = false;
  bool has_idle_timer = false;
  bool has_cpu0_min = false;
  bool has_cpu6_min = false;

  void capture() {
    has_default_pwr = read_sysfs(kSysDefaultPwr, default_pwr);
    has_idle_timer = read_sysfs(kSysIdleTimer, idle_timer);
    has_cpu0_min = read_sysfs(kSysCpu0Min, cpu0_min);
    has_cpu6_min = read_sysfs(kSysCpu6Min, cpu6_min);
    // Avoid capturing temporary Samsung launch-boost floors (e.g. 2112000) as idle min.
    std::string hw0, hw6;
    if (read_sysfs(kSysCpu0HwMin, hw0) && has_cpu0_min && strtol(cpu0_min.c_str(), nullptr, 10) > 787200) {
      cpu0_min = hw0;
    }
    if (read_sysfs(kSysCpu6HwMin, hw6) && has_cpu6_min && strtol(cpu6_min.c_str(), nullptr, 10) > 883200) {
      cpu6_min = hw6;
    }
    logf("saved sysfs: default_pwr=%s idle_timer=%s cpu0_min=%s cpu6_min=%s",
         has_default_pwr ? default_pwr.c_str() : "?",
         has_idle_timer ? idle_timer.c_str() : "?",
         has_cpu0_min ? cpu0_min.c_str() : "?",
         has_cpu6_min ? cpu6_min.c_str() : "?");
  }

  void restore() const {
    if (has_default_pwr) write_sysfs(kSysDefaultPwr, default_pwr.c_str());
    if (has_idle_timer) write_sysfs(kSysIdleTimer, idle_timer.c_str());
    if (has_cpu0_min) write_sysfs(kSysCpu0Min, cpu0_min.c_str());
    if (has_cpu6_min) write_sysfs(kSysCpu6Min, cpu6_min.c_str());
  }
};

int run_cmd(const char* cmd, std::string* output = nullptr) {
  FILE* fp = popen(cmd, "r");
  if (!fp) return -1;
  char buf[512];
  if (output) output->clear();
  while (fgets(buf, sizeof(buf), fp)) {
    if (output && output->size() < 8192) output->append(buf);
  }
  int st = pclose(fp);
  if (WIFEXITED(st)) return WEXITSTATUS(st);
  return -1;
}

bool check_foreground_and_awake(int& task_id_out) {
  task_id_out = -1;
  std::string pwr;
  if (run_cmd("dumpsys power 2>/dev/null | grep -m1 'mWakefulness='", &pwr) != 0) return false;
  if (pwr.find("mWakefulness=Awake") == std::string::npos) return false;

  std::string act;
  if (run_cmd("dumpsys activity activities 2>/dev/null | grep -E 'topResumedActivity=|mResumedActivity:'", &act) != 0)
    return false;

  const char* needle = "dev.idroid.panel/.MainActivity";
  size_t pos = act.find(needle);
  if (pos == std::string::npos) return false;

  // Parse task id token like " t10237}" or " t10237 "
  size_t tpos = act.find(" t", pos);
  if (tpos == std::string::npos) return false;
  long tid = strtol(act.c_str() + tpos + 2, nullptr, 10);
  if (tid <= 0) return false;
  task_id_out = static_cast<int>(tid);
  return true;
}

bool has_key(const unsigned long* bits, int code) {
  const int word = code / (sizeof(unsigned long) * 8);
  const int bit = code % (sizeof(unsigned long) * 8);
  return (bits[word] & (1UL << bit)) != 0;
}

struct InputDev {
  int fd;
  bool has_up;
  bool has_down;
};

void input_thread_fn() {
  std::vector<InputDev> devs;
  DIR* dir = opendir("/dev/input");
  if (!dir) {
    logf("failed to open /dev/input: %s", strerror(errno));
    return;
  }
  constexpr size_t kKeyWords = (KEY_MAX + sizeof(unsigned long) * 8) / (sizeof(unsigned long) * 8);
  while (dirent* e = readdir(dir)) {
    if (strncmp(e->d_name, "event", 5) != 0) continue;
    char path[128];
    snprintf(path, sizeof(path), "/dev/input/%s", e->d_name);
    int fd = open(path, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
    if (fd < 0) continue;
    unsigned long bits[kKeyWords] = {};
    if (ioctl(fd, EVIOCGBIT(EV_KEY, sizeof(bits)), bits) >= 0) {
      bool up = has_key(bits, KEY_VOLUMEUP);
      bool down = has_key(bits, KEY_VOLUMEDOWN);
      if (up || down) {
        char name[128] = "unknown";
        ioctl(fd, EVIOCGNAME(sizeof(name)), name);
        logf("watching input %s (%s): up=%d down=%d", path, name, up ? 1 : 0, down ? 1 : 0);
        devs.push_back({fd, up, down});
        continue;
      }
    }
    close(fd);
  }
  closedir(dir);

  if (devs.empty()) {
    logf("no volume key input devices found");
    return;
  }

  std::vector<pollfd> pfds(devs.size());
  for (size_t i = 0; i < devs.size(); ++i) {
    pfds[i].fd = devs[i].fd;
    pfds[i].events = POLLIN;
  }

  bool up_down = false;
  bool down_down = false;
  int64_t both_since = 0;
  bool fired_this_hold = false;

  while (!g_stop.load(std::memory_order_acquire)) {
    int timeout_ms = (up_down && down_down && !fired_this_hold) ? 50 : 200;
    int r = poll(pfds.data(), static_cast<nfds_t>(pfds.size()), timeout_ms);
    if (r > 0) {
      for (size_t i = 0; i < pfds.size(); ++i) {
        if (!(pfds[i].revents & POLLIN)) continue;
        struct input_event ev[16];
        ssize_t n;
        while ((n = read(devs[i].fd, ev, sizeof(ev))) > 0) {
          size_t count = static_cast<size_t>(n) / sizeof(struct input_event);
          for (size_t j = 0; j < count; ++j) {
            if (ev[j].type != EV_KEY) continue;
            if (ev[j].code == KEY_VOLUMEUP) up_down = (ev[j].value != 0);
            else if (ev[j].code == KEY_VOLUMEDOWN) down_down = (ev[j].value != 0);
          }
        }
      }
    }

    if (up_down && down_down) {
      int64_t now = now_ns();
      if (both_since == 0) {
        both_since = now;
        fired_this_hold = false;
      } else if (!fired_this_hold && g_active.load(std::memory_order_acquire) && now - both_since >= kLongPressNs) {
        fired_this_hold = true;
        logf("VolUp + VolDown long-press detected -> exiting iDroid lock");
        g_exit_requested.store(true, std::memory_order_release);
        wake_main();
      }
    } else {
      both_since = 0;
      fired_this_hold = false;
    }
  }

  for (const auto& d : devs) close(d.fd);
}

}  // namespace

int main() {
  if (pipe2(g_wake_pipe, O_NONBLOCK | O_CLOEXEC) != 0) return 1;
  g_log = fopen(kLogPath, "w");
  if (g_log) setvbuf(g_log, nullptr, _IOLBF, 0);

  if (FILE* pf = fopen(kPidPath, "w")) {
    fprintf(pf, "%d\n", static_cast<int>(getpid()));
    fclose(pf);
  }

  signal(SIGTERM, on_signal);
  signal(SIGINT, on_signal);
  signal(SIGHUP, on_signal);

  logf("s26-boostd starting (pid=%d)", static_cast<int>(getpid()));
  SavedSysfs saved;
  saved.capture();

  std::thread input_thr(input_thread_fn);

  bool active = false;
  int64_t cooldown_until = 0;

  auto enter_active = [&](int task_id) {
    saved.capture();
    write_sysfs(kSysDefaultPwr, kBoostDefaultPwr);
    write_sysfs(kSysIdleTimer, kBoostIdleTimer);
    write_sysfs(kSysCpu0Min, kBoostCpu0Min);
    write_sysfs(kSysCpu6Min, kBoostCpu6Min);

    char cmd[512];
    std::string out;
    snprintf(cmd, sizeof(cmd),
             "settings put global navigation_bar_gesture_while_hidden 1 && "
             "settings put global navigation_bar_gesture_hint 0 && "
             "settings put secure navigation_mode 2 && "
             "cmd overlay enable-exclusive --user 0 --category %s 2>&1",
             kOverlayHideNav);
    int rc_ov = run_cmd(cmd, &out);
    logf("hide nav -> rc=%d (%s)", rc_ov, out.c_str());

    snprintf(cmd, sizeof(cmd), "am task lock %d 2>&1", task_id);
    int rc_lock = run_cmd(cmd, &out);
    logf("am task lock %d -> rc=%d (%s)", task_id, rc_lock, out.c_str());

    active = true;
    g_active.store(true, std::memory_order_release);
  };

  auto exit_and_restore = [&](bool go_home) {
    std::string out;
    int rc_lock = run_cmd("am task lock stop 2>&1", &out);
    logf("am task lock stop -> rc=%d (%s)", rc_lock, out.c_str());

    char cmd[512];
    snprintf(cmd, sizeof(cmd),
             "settings put global navigation_bar_gesture_while_hidden 0 && "
             "settings put global navigation_bar_gesture_hint 1 && "
             "settings put secure navigation_mode 0 && "
             "cmd overlay enable-exclusive --user 0 --category %s 2>&1",
             kOverlayThreeBtn);
    int rc_ov = run_cmd(cmd, &out);
    logf("restore threebutton -> rc=%d (%s)", rc_ov, out.c_str());

    saved.restore();
    active = false;
    g_active.store(false, std::memory_order_release);

    if (go_home) {
      int rc_home = run_cmd("input keyevent KEYCODE_HOME 2>&1", &out);
      logf("input keyevent HOME -> rc=%d", rc_home);
      cooldown_until = now_ns() + kExitCooldownNs;
    }
  };

  while (!g_stop.load(std::memory_order_acquire)) {
    if (g_exit_requested.exchange(false, std::memory_order_acq_rel)) {
      if (active) exit_and_restore(true);
    } else {
      int task_id = -1;
      bool fg = check_foreground_and_awake(task_id);
      int64_t now = now_ns();
      if (fg && !active && now >= cooldown_until) {
        enter_active(task_id);
      } else if (!fg && active) {
        logf("foreground/awake lost -> restoring");
        exit_and_restore(false);
      }
    }

    struct pollfd pfd = {g_wake_pipe[0], POLLIN, 0};
    poll(&pfd, 1, 400);
    if (pfd.revents & POLLIN) {
      char buf[32];
      while (read(g_wake_pipe[0], buf, sizeof(buf)) > 0) {}
    }
  }

  if (active) {
    logf("signal exit -> restoring");
    exit_and_restore(false);
  }

  input_thr.join();
  unlink(kPidPath);
  logf("s26-boostd stopped");
  if (g_log) fclose(g_log);
  return 0;
}
