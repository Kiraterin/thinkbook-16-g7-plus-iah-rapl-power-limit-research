#!/usr/bin/env python3
# power-probe - measure what the package power limit *actually* is.
#
# The OS-visible RAPL "long_term" (PL1) value can say 85 W while the EC still
# enforces 45 W.  To tell the two apart, put the machine under a saturated
# CPU load for a few seconds and integrate the package energy counter.
#
#   sudo power-probe                 # 15 s, one busy loop per CPU
#   sudo power-probe --seconds 30
#
# If the measured average lands near the OS-visible PL1, the limit is real and
# the OS side is the problem.  If it saturates around a lower number, the EC /
# firmware is the one holding the machine back -- and no amount of sysfs
# poking will change it.

import argparse
import os
import subprocess
import sys
import time

RAPL = "/sys/class/powercap/intel-rapl:0"
ENERGY = RAPL + "/energy_uj"
MAXRANGE = RAPL + "/max_energy_range_uj"

MAX_PROC = 16

LOOP = ("import itertools\n"
        "for _ in itertools.count():\n"
        "    pass\n")


def read_int(path):
    try:
        with open(path) as fh:
            return int(fh.read().strip())
    except OSError:
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=15.0)
    ap.add_argument("--procs", type=int, default=os.cpu_count() or 4)
    args = ap.parse_args()

    if os.geteuid() != 0:
        print("power-probe: RAPL energy counters are root-only; "
              "run with sudo", file=sys.stderr)
        return 1

    maxrange = read_int(MAXRANGE) or (1 << 32)
    pl1 = read_int(RAPL + "/constraint_0_power_limit_uw")
    pl2 = read_int(RAPL + "/constraint_1_power_limit_uw")

    print("OS-visible limits: "
          f"PL1={pl1 / 1e6 if pl1 else -1:.0f}W "
          f"PL2={pl2 / 1e6 if pl2 else -1:.0f}W")

    procs = []
    try:
        for _ in range(args.procs):
            procs.append(subprocess.Popen(
                [sys.executable, "-c", LOOP],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        time.sleep(1.0)  # let the clocks ramp up

        start = read_int(ENERGY)
        peak = read_int(ENERGY)
        start_t = time.monotonic()
        samples = []
        prev, prev_t = start, start_t
        while time.monotonic() - start_t < args.seconds:
            time.sleep(0.5)
            now, now_t = read_int(ENERGY), time.monotonic()
            if now is None or prev is None:
                continue
            delta = now - prev
            if delta < 0:
                delta += maxrange
            samples.append(delta / (now_t - prev_t) / 1e6)
            prev, prev_t = now, now_t
    finally:
        for p in procs:
            p.terminate()
        for p in procs:
            try:
                p.wait(timeout=2)
            except subprocess.TimeoutExpired:
                p.kill()

    if not samples:
        print("power-probe: no samples collected", file=sys.stderr)
        return 1

    samples.sort()
    avg = sum(samples) / len(samples)
    print(f"samples: {len(samples)}  min={samples[0]:.1f}W  "
          f"median={samples[len(samples) // 2]:.1f}W  "
          f"max={samples[-1]:.1f}W  avg={avg:.1f}W")
    if pl1:
        ratio = avg / (pl1 / 1e6)
        print(f"average / PL1 = {ratio:.2f}")
        if ratio < 0.8:
            print("VERDICT: the machine is being held below its OS-visible "
                  "PL1 -> the limit comes from the EC/firmware, not from Linux.")
        else:
            print("VERDICT: the OS-visible PL1 is being honoured.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
