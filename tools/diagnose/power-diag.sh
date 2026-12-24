#!/usr/bin/env bash
# power-diag - snapshot everything that decides "performance release" on a
# Lenovo ThinkBook/IdeaPad running TLP.
#
# Usage:  power-diag > /tmp/power-diag.txt      (run as root for full detail)
#         power-diag --short                   (just the moving parts)

set -u

SHORT=0
[ "${1:-}" = "--short" ] && SHORT=1

rd() {  # rd <file> [label]
    local f="$1" label="${2:-$1}" v
    if [ -r "$f" ]; then
        v="$(cat "$f" 2>/dev/null)"
        printf '%-46s %s\n' "$label" "$v"
    else
        printf '%-46s %s\n' "$label" "(unreadable: $f)"
    fi
}

hdr() { printf '\n===== %s =====\n' "$*"; }

printf 'power-diag @ %s\n' "$(date -Is)"
printf 'kernel     : %s\n' "$(uname -r)"
printf 'uptime     : %s\n' "$(uptime -p 2>/dev/null)"

hdr "power source"
rd /sys/class/power_supply/ACAD/online            "ACAD online"
rd /sys/class/power_supply/ACAD/type              "ACAD type"
for b in /sys/class/power_supply/BAT*; do
    [ -d "$b" ] || continue
    rd "$b/status"      "$(basename "$b") status"
    rd "$b/capacity"    "$(basename "$b") capacity %"
    rd "$b/power_now"   "$(basename "$b") power_now uW"
    rd "$b/voltage_now" "$(basename "$b") voltage_now uV"
done

hdr "TLP state"
rd /run/tlp/run.conf        "TLP run.conf exists"
if [ -r /run/tlp/run.conf ]; then
    grep -E '^(TLP_ENABLE|TLP_AUTO_SWITCH|TLP_PROFILE_AC|TLP_PROFILE_BAT|PLATFORM_PROFILE_ON_|CPU_ENERGY_PERF_POLICY_ON_|CPU_SCALING_GOVERNOR_ON_)' \
        /run/tlp/run.conf
fi
rd /run/tlp/last_pwr        "TLP last_pwr (profile, source)"
rd /run/tlp/manual_mode     "TLP manual_mode"
if [ "$SHORT" -eq 0 ]; then
    date -r /run/tlp/last_pwr '+last_pwr mtime: %F %T' 2>/dev/null
fi

hdr "platform profile (what the EC is told)"
rd /sys/firmware/acpi/platform_profile          "acpi platform_profile"
rd /sys/firmware/acpi/platform_profile_choices  "acpi profile_choices"
for d in /sys/class/platform-profile/*/; do
    [ -d "$d" ] || continue
    rd "$d/name"    "$(basename "$d") name"
    rd "$d/profile" "$(basename "$d") profile"
done

hdr "RAPL power limits (what the firmware currently allows)"
for d in /sys/class/powercap/intel-rapl:0; do
    for c in "$d"/constraint_*; do
        [ -e "$c" ] || continue
        case "$c" in
            *name)            NAME=$(cat "$c" 2>/dev/null) ;;
            *power_limit_uw)  printf '%-46s %s uW (%s W)\n' "$NAME PL (power_limit_uw)" "$(cat "$c")" "$(( $(cat "$c" 2>/dev/null) / 1000000 ))" ;;
            *max_power_uw)    printf '%-46s %s uW\n' "$NAME max (max_power_uw)" "$(cat "$c")" ;;
            *time_window_us)  printf '%-46s %s us\n' "$NAME window" "$(cat "$c")" ;;
        esac
    done
done

hdr "cpu / pstate / EPP"
rd /sys/devices/system/cpu/intel_pstate/status       "intel_pstate status"
rd /sys/devices/system/cpu/intel_pstate/no_turbo     "no_turbo"
rd /sys/devices/system/cpu/intel_pstate/max_perf_pct "max_perf_pct"
rd /sys/devices/system/cpu/intel_pstate/min_perf_pct "min_perf_pct"
for p in /sys/devices/system/cpu/cpufreq/policy0; do
    rd "$p/scaling_driver"                    "scaling_driver"
    rd "$p/scaling_governor"                  "scaling_governor"
    rd "$p/energy_performance_preference"     "EPP policy0"
    rd "$p/scaling_min_freq"                  "scaling_min_freq kHz"
    rd "$p/scaling_max_freq"                  "scaling_max_freq kHz"
    rd "$p/cpuinfo_max_freq"                  "cpuinfo_max_freq kHz"
done
if [ "$SHORT" -eq 0 ]; then
    echo "current freqs (kHz, all cpus):"
    for c in /sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_cur_freq; do
        [ -r "$c" ] && printf '  %-28s %s\n' "$(echo "$c" | cut -d/ -f6)" "$(cat "$c")"
    done
fi

hdr "intel GPU"
for g in /sys/class/drm/card*/; do
    [ -d "$g/device" ] || continue
    drv=$(basename "$(readlink -f "$g/device/driver" 2>/dev/null)" 2>/dev/null)
    [ -n "$drv" ] || continue
    printf '%-46s %s\n' "$(basename "$g") driver" "$drv"
    rd "$g/gt_min_freq_mhz"   "gt_min_freq_mhz"
    rd "$g/gt_max_freq_mhz"   "gt_max_freq_mhz"
    rd "$g/gt_boost_freq_mhz" "gt_boost_freq_mhz"
    rd "$g/gt_cur_freq_mhz"   "gt_cur_freq_mhz"
    rd "$g/gt_RP0_freq_mhz"   "gt_RP0_freq_mhz"
    rd "$g/gt_RPn_freq_mhz"   "gt_RPn_freq_mhz"
    rd "$g/device/power/runtime_status" "runtime_status"
done

hdr "ideapad EC"
for f in fan_mode conservation_mode usb_charging fn_lock; do
    rd "/sys/bus/platform/devices/VPC2004:00/$f" "VPC2004 $f"
done

hdr "thermal"
for z in /sys/class/thermal/thermal_zone*; do
    [ -r "$z/type" ] || continue
    printf '%-46s %s C\n' "$(cat "$z/type")" "$(( $(cat "$z/temp" 2>/dev/null) / 1000 ))"
done

if [ "$SHORT" -eq 0 ]; then
    hdr "recent suspend / resume"
    journalctl -b -k --no-pager 2>/dev/null \
        | grep -E 'PM: suspend (entry|exit)|ACPI: EC: interrupt' | tail -12

    hdr "recent AC / profile related kernel messages"
    journalctl -b -k --no-pager 2>/dev/null \
        | grep -Ei 'AC Adapter|platform_profile|rapl|thermal.*throttl|ideapad|dytc' | tail -20

    hdr "TLP messages in this boot"
    journalctl -b -t tlp --no-pager 2>/dev/null | tail -30

    hdr "tbrapl-powerguard messages in this boot"
    journalctl -b -u thinkbook-rapl-powerguard.service --no-pager 2>/dev/null | tail -40

    hdr "tlp-stat -s"
    tlp-stat -s 2>&1 | tail -20

    hdr "tlp-stat -p (processor section)"
    tlp-stat -p 2>&1 | head -40
fi
