#!/usr/bin/env python3
# power-monitor - evidence collector for "performance release went wrong".
#
# Why this exists
# ---------------
# The interesting failure is rare and only reproducible in the wild, so the
# only reliable way to find it is to have a dense, always-on record of the
# things that *decide* the power budget on this machine:
#
#   * AC online/offline              (the trigger)
#   * ACPI platform profile          (what TLP told the EC)
#   * TLP's own recorded profile     (what TLP believes it did)
#   * RAPL PL1 / PL2 / max_power_uw  (what the firmware currently allows)
#   * EPP / governor / max_perf_pct  (what the CPU is asked to do)
#   * package + platform watts       (what the machine actually pulls)
#   * CPU utilisation + frequency    (whether it is being held back)
#   * GPU frequency                  (wallpaper/compositor smoothness)
#   * temperature + EC fan_mode      (thermal context)
#
# A sample every couple of seconds is enough: the failure lasts minutes, and
# a 10 h session is only a few MB.
#
# Usage
# -----
#   power-monitor                      # run the collector
#   power-monitor status               # current snapshot
#   power-monitor mark "卡了"           # drop a marker at the interesting moment
#   power-monitor report --hours 12    # human summary of what was recorded
#
# Default output directory depends on the user: root writes to
# /var/log/power-monitor, a normal user writes to
# ~/.local/state/power-monitor (or $XDG_STATE_HOME/power-monitor).
# POWER_MONITOR_DIR or --outdir overrides it.

import argparse
import datetime as dt
import glob
import gzip
import logging
import shutil
import os
import re
import signal
import sys
import time
from pathlib import Path

LOG = logging.getLogger("power-monitor")

def default_outdir():
    """Where to write by default.

    root  -> /var/log/power-monitor (system service)
    user  -> $XDG_STATE_HOME/power-monitor or ~/.local/state/power-monitor
             (a normal user cannot create /var/log/power-monitor)
    POWER_MONITOR_DIR overrides both.
    """
    override = os.environ.get("POWER_MONITOR_DIR")
    if override:
        return override
    if os.geteuid() == 0:
        return "/var/log/power-monitor"
    state = os.environ.get("XDG_STATE_HOME") or os.path.join(
        os.path.expanduser("~"), ".local", "state")
    return os.path.normpath(os.path.join(state, "power-monitor"))


DEFAULT_OUTDIR = default_outdir()

POWERCAP = Path("/sys/class/powercap")
AC = Path("/sys/class/power_supply/ACAD/online")
BAT = Path("/sys/class/power_supply/BAT1")
ACPI_PROFILE = Path("/sys/firmware/acpi/platform_profile")
TLP_LASTPWR = Path("/run/tlp/last_pwr")
CPU0 = Path("/sys/devices/system/cpu/cpufreq/policy0")
INTEL_PSTATE = Path("/sys/devices/system/cpu/intel_pstate")
VPC = Path("/sys/bus/platform/devices/VPC2004:00")
TCPU = Path("/sys/class/thermal/thermal_zone6/temp")

FIELDS = [
    "ts", "ac", "bat", "cap", "bat_w", "profile", "tlp",
    "pl1", "pl2", "pl1_max", "pl1_mmio", "pl2_mmio", "epp", "gov", "max_perf_pct",
    "freq_avg", "freq_max", "util", "pkg_w", "psys_w",
    "tcpu", "gpu_mhz", "fan",
]


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #

def read(path):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return None


def read_int(path):
    val = read(path)
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def iso(ts=None):
    return (ts or dt.datetime.now()).astimezone().isoformat(timespec="seconds")


def clock_boottime():
    """Monotonic clock that keeps counting through suspend (time.monotonic
    stops during s2idle, which would hide suspend/resume gaps)."""
    try:
        return time.clock_gettime(time.CLOCK_BOOTTIME)
    except (AttributeError, ValueError):
        return time.time()


def cpu_times():
    try:
        with open("/proc/stat", encoding="ascii") as fh:
            parts = fh.readline().split()
        vals = [int(x) for x in parts[1:]]
        return vals[3] + vals[4], sum(vals)  # idle, total
    except (OSError, ValueError, IndexError):
        return None


class Rapl:
    """Wrap a RAPL energy counter and turn deltas into watts."""

    def __init__(self, path):
        self.path = Path(path)
        self.energy = self.path / "energy_uj"
        self.wrap = read_int(self.path / "max_energy_range_uj") or (1 << 32)
        self._prev = None
        self._prev_t = None

    def sample(self, now):
        cur = read_int(self.energy)
        if cur is None:
            return None
        if self._prev is None:
            self._prev, self._prev_t = cur, now
            return None
        delta = cur - self._prev
        if delta < 0:
            delta += self.wrap
        span = now - self._prev_t
        self._prev, self._prev_t = cur, now
        if span <= 0:
            return None
        return delta / span / 1e6


def find_domain(name):
    for entry in sorted(POWERCAP.glob("intel-rapl*")):
        if read(entry / "name") == name:
            return entry
    return None


def pkg_domains():
    """Return the (acpi, mmio) package-0 domain paths; either may be None."""
    acpi = mmio = None
    for entry in sorted(POWERCAP.glob("intel-rapl*")):
        if read(entry / "name") != "package-0":
            continue
        if "-mmio" in entry.name:
            mmio = mmio or entry
        else:
            acpi = acpi or entry
    return acpi, mmio


def pkg_domain():
    return pkg_domains()[0] or Path("/nonexistent")


def gpu_cur_freq():
    for entry in sorted(glob.glob("/sys/class/drm/card*/gt_cur_freq_mhz")):
        val = read_int(entry)
        if val is not None:
            return val
    return None


def cpu_freqs():
    vals = []
    for entry in glob.glob("/sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_cur_freq"):
        val = read_int(entry)
        if val:
            vals.append(val)
    if not vals:
        return None, None
    return sum(vals) / len(vals) / 1000.0, max(vals) / 1000.0


def today_csv(outdir):
    return Path(outdir) / f"monitor-{dt.date.today().isoformat()}.csv"


def append_csv(outdir, row):
    path = today_csv(outdir)
    new = not path.exists() or path.stat().st_size == 0
    with open(path, "a", encoding="utf-8") as fh:
        if new:
            fh.write(",".join(FIELDS) + "\n")
            try:
                os.chmod(path, 0o640)
            except OSError:
                pass
        fh.write(",".join("" if row.get(k) is None else str(row[k])
                          for k in FIELDS) + "\n")


def log_event(outdir, message):
    line = f"{iso()} {message}"
    try:
        with open(Path(outdir) / "events.log", "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass
    LOG.info(message)


def cleanup(outdir, keep_days=30, compress_days=2):
    """Delete samples older than keep_days; gzip CSVs older than compress_days."""
    today = dt.date.today()
    for path in Path(outdir).glob("monitor-*.csv*"):
        m = re.fullmatch(r"monitor-(\d{4}-\d{2}-\d{2})\.csv(\.gz)?", path.name)
        if not m:
            continue
        try:
            day = dt.date.fromisoformat(m.group(1))
        except ValueError:
            continue
        if day < today - dt.timedelta(days=keep_days):
            path.unlink(missing_ok=True)
            continue
        if (not path.name.endswith(".gz")
                and day < today - dt.timedelta(days=compress_days)):
            gz = path.with_name(path.name + ".gz")
            tmp = path.with_name(path.name + ".gz.tmp")
            try:
                with open(path, "rb") as src, gzip.open(tmp, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                os.replace(tmp, gz)
                path.unlink(missing_ok=True)
            except OSError:
                tmp.unlink(missing_ok=True)


# --------------------------------------------------------------------------- #
# sampling
# --------------------------------------------------------------------------- #

def collect(rapl, psys, cpu_prev, domains):
    now = time.time()
    idle_total = cpu_times()
    util = None
    if cpu_prev and idle_total:
        d_idle = idle_total[0] - cpu_prev[0]
        d_total = idle_total[1] - cpu_prev[1]
        if d_total > 0:
            util = round(max(0.0, 100.0 * (1 - d_idle / d_total)), 1)

    freq_avg, freq_max = cpu_freqs()
    acpi_pkg, mmio_pkg = domains
    pkg = acpi_pkg or Path("/nonexistent")
    mmio = mmio_pkg or Path("/nonexistent")
    bat_w = read_int(BAT / "power_now")
    tcpu = read_int(TCPU)
    pkg_w = rapl.sample(now) if rapl else None
    psys_w = psys.sample(now) if psys else None
    row = {
        "ts": iso(),
        "ac": read(AC),
        "bat": read(BAT / "status"),
        "cap": read(BAT / "capacity"),
        "bat_w": round(bat_w / 1e6, 2) if bat_w else None,
        "profile": read(ACPI_PROFILE),
        "tlp": read(TLP_LASTPWR),
        "pl1": read_int(pkg / "constraint_0_power_limit_uw"),
        "pl2": read_int(pkg / "constraint_1_power_limit_uw"),
        "pl1_max": read_int(pkg / "constraint_0_max_power_uw"),
        "pl1_mmio": read_int(mmio / "constraint_0_power_limit_uw"),
        "pl2_mmio": read_int(mmio / "constraint_1_power_limit_uw"),
        "epp": read(CPU0 / "energy_performance_preference"),
        "gov": read(CPU0 / "scaling_governor"),
        "max_perf_pct": read(INTEL_PSTATE / "max_perf_pct"),
        "freq_avg": round(freq_avg, 0) if freq_avg else None,
        "freq_max": round(freq_max, 0) if freq_max else None,
        "util": util,
        "pkg_w": round(pkg_w, 1) if pkg_w is not None else None,
        "psys_w": round(psys_w, 1) if psys_w is not None else None,
        "tcpu": round(tcpu / 1000.0, 1) if tcpu else None,
        "gpu_mhz": gpu_cur_freq(),
        "fan": read(VPC / "fan_mode"),
    }
    return row, idle_total


# --------------------------------------------------------------------------- #
# daemon
# --------------------------------------------------------------------------- #

def run_daemon(args):
    outdir = args.outdir
    try:
        os.makedirs(outdir, exist_ok=True)
    except OSError as exc:
        LOG.error("cannot create %s: %s (use --outdir or POWER_MONITOR_DIR)", outdir, exc)
        return 2
    try:
        os.chmod(outdir, 0o750)
    except OSError:
        pass
    cleanup(outdir, args.keep_days, args.compress_days)

    domains = pkg_domains()
    rapl = Rapl(domains[0]) if domains[0] else None
    psys = Rapl(find_domain("psys")) if find_domain("psys") else None
    if rapl is None:
        LOG.warning("no package RAPL domain: package watts will be missing")

    stop = False

    def _stop(_signum, _frame):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    log_event(outdir, f"START interval={args.interval}s outdir={outdir} "
                      f"pkg_rapl={bool(rapl)} psys_rapl={bool(psys)} "
                      f"acpi_domain={domains[0]} mmio_domain={domains[1]}")

    last = {}
    last_cpu = cpu_times()
    last_wall = time.time()
    last_mono = clock_boottime()
    next_cleanup = clock_boottime() + 3600

    while not stop:
        wall = time.time()
        mono = clock_boottime()

        # A long gap between iterations means suspend/resume happened.
        gap = mono - last_mono
        if gap > args.interval * 3 + 3:
            log_event(outdir, f"SUSPEND/RESUME gap={gap:.0f}s "
                              f"ac={read(AC)} profile={read(ACPI_PROFILE)} "
                              f"tlp={read(TLP_LASTPWR)}")

        row, cpu_now = collect(rapl, psys, last_cpu, domains)
        append_csv(outdir, row)

        # Emit an event line whenever one of the decision inputs changes.
        for key, label in (("ac", "AC"), ("profile", "platform_profile"),
                           ("tlp", "tlp_state"), ("pl1", "PL1"),
                           ("pl2", "PL2"), ("pl1_max", "PL1_max"),
                           ("epp", "EPP"), ("gov", "governor")):
            val = row.get(key)
            if key in last and last[key] != val:
                log_event(outdir, f"CHANGE {label}: {last[key]} -> {val} | "
                                  f"ac={row['ac']} profile={row['profile']} "
                                  f"tlp={row['tlp']} epp={row['epp']} "
                                  f"pkg_w={row['pkg_w']} util={row['util']}")
            last[key] = val

        last_cpu, last_wall, last_mono = cpu_now, wall, mono

        if mono >= next_cleanup:
            cleanup(outdir, args.keep_days, args.compress_days)
            next_cleanup = mono + 3600

        sleep = args.interval - (clock_boottime() - mono)
        if sleep > 0:
            time.sleep(sleep)

    log_event(outdir, "STOP")


# --------------------------------------------------------------------------- #
# subcommands
# --------------------------------------------------------------------------- #

def cmd_mark(args):
    outdir = args.outdir
    try:
        os.makedirs(outdir, exist_ok=True)
    except OSError as exc:
        print(f"cannot create {outdir}: {exc} (use --outdir or POWER_MONITOR_DIR)",
              file=sys.stderr)
        return 2
    text = " ".join(args.text) or "(no note)"
    line = f"{iso()} MARK {text} | ac={read(AC)} profile={read(ACPI_PROFILE)} " \
           f"tlp={read(TLP_LASTPWR)} epp={read(CPU0 / 'energy_performance_preference')} " \
           f"pl1={read_int(pkg_domain() / 'constraint_0_power_limit_uw')}"
    with open(Path(outdir) / "events.log", "a", encoding="utf-8") as fh:
        fh.write(line + "\n")
    print(line)
    return 0


def cmd_status(args):
    acpi_pkg, mmio_pkg = pkg_domains()
    pkg = acpi_pkg or Path("/nonexistent")
    mmio = mmio_pkg or Path("/nonexistent")
    print(f"AC online      : {read(AC)}")
    print(f"battery        : {read(BAT / 'status')} {read(BAT / 'capacity')}%")
    print(f"platform       : {read(ACPI_PROFILE)} "
          f"(choices: {read(Path('/sys/firmware/acpi/platform_profile_choices'))})")
    print(f"TLP state      : {read(TLP_LASTPWR)}")
    print(f"PL1/PL2/max    : {read_int(pkg / 'constraint_0_power_limit_uw')} / "
          f"{read_int(pkg / 'constraint_1_power_limit_uw')} / "
          f"{read_int(pkg / 'constraint_0_max_power_uw')} uW")
    print(f"MMIO PL1/PL2   : {read_int(mmio / 'constraint_0_power_limit_uw')} / "
          f"{read_int(mmio / 'constraint_1_power_limit_uw')} uW")
    print(f"EPP/governor   : {read(CPU0 / 'energy_performance_preference')} / "
          f"{read(CPU0 / 'scaling_governor')}")
    print(f"GPU cur freq   : {gpu_cur_freq()} MHz")
    print(f"outdir         : {args.outdir}")
    print(f"samples today  : {sum(1 for _ in open(today_csv(args.outdir))) - 1 if today_csv(args.outdir).exists() else 0}")
    return 0


def load_rows(outdir, since):
    rows = []
    files = sorted(Path(outdir).glob("monitor-*.csv*"))
    for path in files:
        opener = gzip.open if path.name.endswith(".gz") else open
        with opener(path, "rt", encoding="utf-8") as fh:
            header = fh.readline().strip().split(",")
            for line in fh:
                parts = line.rstrip("\n").split(",")
                if len(parts) != len(header):
                    continue
                row = dict(zip(header, parts))
                if since and row.get("ts", "") < since:
                    continue
                rows.append(row)
    return rows


def _f(row, key):
    val = row.get(key)
    if val in (None, ""):
        return None
    try:
        return float(val)
    except ValueError:
        return None


def _runs(rows, predicate):
    runs = []
    start = None
    prev_ts = None
    for row in rows:
        if predicate(row):
            if start is None:
                start = row["ts"]
            prev_ts = row["ts"]
        else:
            if start is not None:
                runs.append((start, prev_ts))
                start = None
    if start is not None:
        runs.append((start, prev_ts))
    return runs


def _duration(a, b):
    try:
        ta = dt.datetime.fromisoformat(a)
        tb = dt.datetime.fromisoformat(b)
        return int((tb - ta).total_seconds())
    except ValueError:
        return 0


def cmd_report(args):
    since = None
    if args.hours:
        since = (dt.datetime.now().astimezone()
                 - dt.timedelta(hours=args.hours)).isoformat(timespec="seconds")
    rows = load_rows(args.outdir, since)
    if not rows:
        print(f"no samples found in {args.outdir}")
        return 1

    print(f"samples : {len(rows)}")
    print(f"window  : {rows[0]['ts']}  ->  {rows[-1]['ts']}")

    distinct = {}
    for row in rows:
        for key in ("pl1", "pl2", "pl1_max", "epp", "gov"):
            distinct.setdefault(key, [])
            val = row.get(key)
            if val and val not in distinct[key]:
                distinct[key].append(val)
    for key, vals in distinct.items():
        print(f"{key:<8}: {', '.join(vals) if vals else '-'}")

    print("\n-- transitions ----------------------------------------------")
    prev = None
    for row in rows:
        if prev is None:
            prev = row
            continue
        changes = [f"{k}:{prev.get(k)}->{row.get(k)}"
                   for k in ("ac", "profile", "tlp", "pl1", "epp")
                   if prev.get(k) != row.get(k)]
        if changes:
            print(f"{row['ts']}  {'  '.join(changes)}  "
                  f"pkg={row.get('pkg_w')}W util={row.get('util')}% "
                  f"freq={row.get('freq_avg')}MHz")
        prev = row

    print("\n-- suspicious windows ---------------------------------------")
    checks = [
        ("AC plugged but profile is not performance",
         lambda r: r.get("ac") == "1" and r.get("profile") not in ("performance", "")),
        ("AC + performance but MMIO PL1 below the ACPI/OS one",
         lambda r: (r.get("ac") == "1" and r.get("profile") == "performance"
                    and _f(r, "pl1_mmio") is not None
                    and (_f(r, "pl1_mmio") or 0) < 0.8 * (_f(r, "pl1") or 85e6))),
        ("high load with suspiciously low package power",
         lambda r: (r.get("ac") == "1" and r.get("profile") == "performance"
                    and (_f(r, "util") or 0) >= 60
                    and (_f(r, "pkg_w") is not None and (_f(r, "pkg_w") or 0) <= 20))),
        ("on battery but profile is performance",
         lambda r: r.get("ac") == "0" and r.get("profile") == "performance"),
    ]
    for title, pred in checks:
        runs = _runs(rows, pred)
        if not runs:
            print(f"  {title}: none")
            continue
        print(f"  {title}: {len(runs)} window(s)")
        for a, b in runs[:10]:
            print(f"    {a} -> {b}  ({_duration(a, b)}s)")

    events = Path(args.outdir) / "events.log"
    if events.exists():
        print("\n-- markers ------------------------------------------------")
        marks = [ln.rstrip() for ln in events.open(encoding="utf-8")
                 if " MARK " in ln]
        print("\n".join(marks[-20:]) or "  none")

    print("\n-- gaps (> 20 s, likely suspend) ----------------------------")
    prev = None
    gaps = 0
    for row in rows:
        if prev is not None:
            try:
                d = (dt.datetime.fromisoformat(row["ts"])
                     - dt.datetime.fromisoformat(prev["ts"])).total_seconds()
            except ValueError:
                d = 0
            if d > 20:
                gaps += 1
                if gaps <= 15:
                    print(f"  {prev['ts']} -> {row['ts']}  ({int(d)}s)")
        prev = row
    if not gaps:
        print("  none")
    return 0


# --------------------------------------------------------------------------- #

def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Always-on evidence collector for laptop power/performance issues.")
    parser.add_argument("--outdir", default=DEFAULT_OUTDIR)
    parser.add_argument("--interval", type=float, default=2.0,
                        help="seconds between samples (default 2.0)")
    parser.add_argument("--keep-days", type=int, default=30,
                        help="delete sample files older than N days (default 30)")
    parser.add_argument("--compress-days", type=int, default=2,
                        help="gzip sample files older than N days (default 2)")
    parser.add_argument("--debug", action="store_true")
    sub = parser.add_subparsers(dest="cmd")

    p_mark = sub.add_parser("mark", help="write a marker into the log")
    p_mark.add_argument("text", nargs="*")

    sub.add_parser("status", help="print the current state")

    p_rep = sub.add_parser("report", help="summarise recorded samples")
    p_rep.add_argument("--hours", type=float, default=None)

    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stderr,
    )

    if args.cmd == "mark":
        return cmd_mark(args)
    if args.cmd == "status":
        return cmd_status(args)
    if args.cmd == "report":
        return cmd_report(args)
    return run_daemon(args) or 0


if __name__ == "__main__":
    sys.exit(main())
