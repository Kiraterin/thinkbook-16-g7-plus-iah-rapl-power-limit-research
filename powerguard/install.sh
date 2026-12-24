#!/usr/bin/env bash
# Manual install of tbrapl-powerguard (for non-Arch systems).  Run with sudo.
# Arch users: use the PKGBUILD (cd powerguard && makepkg -si) instead.
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [ "${EUID}" -ne 0 ]; then
    echo "install.sh: needs root, run: sudo $0" >&2
    exit 1
fi

if [ ! -e /sys/class/powercap/intel-rapl-mmio:0/constraint_0_power_limit_uw ]; then
    echo "install.sh: no MMIO RAPL domain on this machine." >&2
    exit 1
fi

install -Dm755 "$DIR/powerguard.py" /usr/bin/tbrapl-powerguard
install -Dm644 "$DIR/thinkbook-rapl-powerguard.service" /usr/lib/systemd/system/thinkbook-rapl-powerguard.service

systemctl daemon-reload
systemctl enable thinkbook-rapl-powerguard.service
systemctl restart thinkbook-rapl-powerguard.service  # restart so a re-run loads the new code
sleep 2

systemctl --no-pager --full status thinkbook-rapl-powerguard.service | sed -n '1,12p'
echo
/usr/bin/tbrapl-powerguard --check || true
echo
echo "watch it:  journalctl -u thinkbook-rapl-powerguard.service -f"
