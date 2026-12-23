#!/usr/bin/env bash
# Install the power-monitor evidence collector.  Run with sudo.
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [ "${EUID}" -ne 0 ]; then
    echo "install.sh: needs root, run: sudo $0" >&2
    exit 1
fi

install -Dm755 "$DIR/power-monitor.py" /usr/local/sbin/power-monitor
install -Dm644 "$DIR/power-monitor.service" /etc/systemd/system/power-monitor.service
systemctl daemon-reload
systemctl enable power-monitor.service
systemctl restart power-monitor.service  # restart, not start: re-run must pick up the new binary
sleep 3

systemctl --no-pager --full status power-monitor.service | sed -n '1,12p'
echo
/usr/local/sbin/power-monitor status || true
echo
echo "logs: /var/log/power-monitor/"
echo "mark the moment it stutters:  sudo power-monitor mark \"卡了\""
echo "read it back later:           sudo power-monitor report --hours 24"
