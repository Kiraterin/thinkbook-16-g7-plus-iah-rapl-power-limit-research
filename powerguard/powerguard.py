#!/usr/bin/env python3
# tbrapl-powerguard - keep the *hardware* package power limit at the AC policy value.
#
# What actually goes wrong (ThinkBook 16 G7+ IAH, 21TL, Ultra 9 285H)
# -------------------------------------------------------------------
# There are two RAPL views of the same package:
#
#   /sys/class/powercap/intel-rapl:0        MSR RAPL    policy: 85 W / 115 W
#   /sys/class/powercap/intel-rapl-mmio:0   MMIO RAPL   hardware register
#
# On battery the firmware (EC / Intel DTT) dynamically moves the MMIO PL1
# between ~12 and ~26 W.  On AC the firmware stops updating it: the register
# stays frozen at the last battery value (12-26 W, occasionally 26 W at
# insertion).  The MSR policy, platform_profile, TLP state and EPP all still
# look correct, so nothing in userspace notices.  Only a BIOS power-on
# (reboot) or a manual write of the MMIO domain brings it back to 85/115 W.
#
# So the fix is: after AC insertion, after resume, or when the daemon starts,
# if AC is present and the MMIO register is below the MSR policy, copy the
# policy into the MMIO register and verify the result.  On battery do nothing:
# the EC is supposed to manage the limit there.

import argparse
import logging
import os
import signal
import sys
import time
from pathlib import Path

__version__ = "1.0.0"

LOG = logging.getLogger("powerguard")
ROOT = Path(os.environ.get("POWERGUARD_ROOT", "/"))

AC = ROOT / "sys/class/power_supply/ACAD/online"
MSR = ROOT / "sys/class/powercap/intel-rapl:0"
MMIO = ROOT / "sys/class/powercap/intel-rapl-mmio:0"

CONSTRAINTS = ("constraint_0_power_limit_uw", "constraint_1_power_limit_uw")

SETTLE_SECONDS = 2.0
RESUME_GAP_SECONDS = 5.0
POLL_SECONDS = 1.0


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


def ac_online():
    val = read(AC)
    return None if val is None else val == "1"


def limits(domain):
    return {name: read_int(domain / name) for name in CONSTRAINTS}


def fmt(lim):
    return " ".join(
        f"{n.split('_')[1]}={v / 1e6:.0f}W" if v is not None else f"{n}=?"
        for n, v in lim.items())


def desired_from_msr():
    """The AC policy exposed through the MSR RAPL domain (85/115 W here)."""
    return limits(MSR)


def behind(policy, actual):
    """True if the hardware register is below the policy on any constraint."""
    for name, want in policy.items():
        got = actual.get(name)
        if want is not None and got is not None and got < want:
            return True
    return False


def write_limits(target):
    """Copy the policy values into the MMIO register.  Returns True on success."""
    wrote = False
    for name, value in target.items():
        if value is None:
            continue
        path = MMIO / name
        try:
            with open(path, "w", encoding="ascii") as fh:
                fh.write(str(value) + "\n")
            wrote = True
            LOG.info("wrote %s = %d uW (%s)", path, value, name)
        except OSError as exc:
            LOG.error("write %s failed: %s", path, exc)
    return wrote


def check_and_fix(reason):
    """One check.  Returns (fixed, detail)."""
    ac = ac_online()
    if not ac:
        return False, "on battery, nothing to do (MMIO is EC-managed)"
    policy = desired_from_msr()
    actual = limits(MMIO)
    if not behind(policy, actual):
        return False, "ok: mmio=" + fmt(actual) + " policy=" + fmt(policy)
    LOG.warning("MMIO below AC policy (%s): mmio=%s policy=%s", reason,
                fmt(actual), fmt(policy))
    write_limits(policy)
    time.sleep(0.5)
    after = limits(MMIO)
    if behind(policy, after):
        LOG.error("still below policy after write: mmio=%s", fmt(after))
        return False, "failed: mmio=" + fmt(after)
    LOG.info("lifted: mmio=%s (was %s)", fmt(after), fmt(actual))
    return True, "lifted: " + fmt(after)


def clock_boottime():
    """Monotonic clock that keeps counting through suspend (for resume detection)."""
    try:
        return time.clock_gettime(time.CLOCK_BOOTTIME)
    except (AttributeError, ValueError):
        return time.time()


def cmd_check(args):
    ac = ac_online()
    policy = desired_from_msr()
    actual = limits(MMIO)
    print(f"ac_online : {ac}")
    print(f"policy    : {fmt(policy)}")
    print(f"mmio      : {fmt(actual)}")
    print(f"behind    : {behind(policy, actual) if ac else 'n/a (battery)'}")
    return 0 if (not ac or not behind(policy, actual)) else 1


def cmd_once(args):
    fixed, detail = check_and_fix("manual")
    print(detail)
    return 0 if (fixed or not detail.startswith("failed")) else 1


def cmd_daemon(args):
    stop = False

    def _stop(_sig, _frm):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    last_ac = ac_online()
    last_clock = clock_boottime()
    pending_at = clock_boottime() + SETTLE_SECONDS  # also check once at startup
    LOG.info("started: ac=%s policy=%s mmio=%s", last_ac,
             fmt(desired_from_msr()), fmt(limits(MMIO)))

    while not stop:
        now = clock_boottime()
        ac = ac_online()

        # resume detection: time.monotonic() stops during s2idle, so use
        # CLOCK_BOOTTIME (or wall clock as a fallback) and look for a gap.
        if now - last_clock > RESUME_GAP_SECONDS and ac:
            LOG.info("resume detected (gap %.1fs)", now - last_clock)
            pending_at = now + SETTLE_SECONDS

        if ac != last_ac:
            LOG.info("power source: %s -> %s", last_ac, ac)
            last_ac = ac
            if ac:
                pending_at = now + SETTLE_SECONDS

        if pending_at is not None and now >= pending_at:
            pending_at = None
            check_and_fix("AC insertion/resume/startup")

        last_clock = now
        time.sleep(args.interval)

    LOG.info("stopped")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--interval", type=float, default=POLL_SECONDS)
    ap.add_argument("--log-file", default=None)
    ap.add_argument("--version", action="version", version="tbrapl-powerguard " + __version__)
    args = ap.parse_args(argv)

    handlers = [logging.StreamHandler(sys.stderr)]
    if args.log_file:
        handlers.append(logging.FileHandler(args.log_file))
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s",
                        handlers=handlers)

    if args.check:
        return cmd_check(args)
    if args.once:
        return cmd_once(args)
    return cmd_daemon(args) or 0


if __name__ == "__main__":
    sys.exit(main())
