#!/usr/bin/env bash
# unstick.sh - try, one step at a time, to lift the EC-enforced RAPL cap.
#
# Run as root:  sudo bash diagnose/unstick.sh
#
# Each step prints both package RAPL domains before/after, so we can see which
# interface actually moves the hardware limit:
#   intel-rapl:0        ACPI RAPL view  (what the OS/firmware reports)
#   intel-rapl-mmio:0   MMIO RAPL view  (what the hardware register holds)
# The symptom we are chasing: ACPI says 85W, MMIO says 26W, all-core frequency
# sits around 1.8 GHz under full load.

set -u

ACPI=/sys/class/powercap/intel-rapl:0
MMIO=/sys/class/powercap/intel-rapl-mmio:0
PROFILE=/sys/firmware/acpi/platform_profile

if [ "${EUID}" -ne 0 ]; then
    echo "unstick.sh: needs root, run: sudo bash $0" >&2
    exit 1
fi

read_limit() { cat "$1" 2>/dev/null || echo 0; }

show() {
    local avg
    avg=$(cat /sys/devices/system/cpu/cpu*/cpufreq/scaling_cur_freq 2>/dev/null \
          | awk '{s+=$1; if ($1>m) m=$1} END {if (NR) printf "%d/%d", s/NR/1000, m/1000; else printf "?/?"}')
    printf '%-30s acpi PL1/PL2=%-8s/%-8s  mmio PL1/PL2=%-8s/%-8s  profile=%-12s freq_avg/max=%s MHz\n' \
        "$1" \
        "$(( $(read_limit $ACPI/constraint_0_power_limit_uw) / 1000000 ))" \
        "$(( $(read_limit $ACPI/constraint_1_power_limit_uw) / 1000000 ))" \
        "$(( $(read_limit $MMIO/constraint_0_power_limit_uw) / 1000000 ))" \
        "$(( $(read_limit $MMIO/constraint_1_power_limit_uw) / 1000000 ))" \
        "$(cat $PROFILE 2>/dev/null)" "$avg"
}

measure_load() {
    # 5 s of AES with one worker per CPU, then report what actually happened
    local i
    openssl speed -multi "$(nproc)" -seconds 5 aes-256-gcm >/dev/null 2>&1 &
    local pid=$!
    sleep 1
    for i in 1 2 3 4; do
        show "  under load $i"
        sleep 1
    done
    wait "$pid" 2>/dev/null
}

show "start"
echo

echo "== 1) bounce the platform profile: balanced -> performance =="
echo balanced > "$PROFILE" 2>&1 || echo "  write failed: $?"
sleep 1
echo performance > "$PROFILE" 2>&1 || echo "  write failed: $?"
sleep 1
show "after profile bounce"
echo

echo "== 2) write PL1/PL2 through the ACPI RAPL domain =="
# 85 W is the value the ACPI domain already shows; the kernel may clamp to
# max_power_uw (45 W) -- the clamped result is itself useful information.
echo 85000000 > "$ACPI/constraint_0_power_limit_uw" 2>&1 \
    && echo "  PL1 write accepted" || echo "  PL1 write rejected"
echo 115000000 > "$ACPI/constraint_1_power_limit_uw" 2>&1 \
    && echo "  PL2 write accepted" || echo "  PL2 write rejected"
sleep 1
show "after ACPI write"
echo

echo "== 3) write PL1/PL2 through the MMIO domain =="
echo 85000000 > "$MMIO/constraint_0_power_limit_uw" 2>&1 \
    && echo "  PL1 write accepted" || echo "  PL1 write rejected"
echo 115000000 > "$MMIO/constraint_1_power_limit_uw" 2>&1 \
    && echo "  PL2 write accepted" || echo "  PL2 write rejected"
sleep 1
show "after MMIO write"
echo

echo "== 4) what does the hardware actually allow under load? =="
measure_load
show "end"
