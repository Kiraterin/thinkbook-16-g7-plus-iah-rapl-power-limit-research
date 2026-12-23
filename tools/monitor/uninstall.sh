#!/usr/bin/env bash
# Remove the power-monitor collector.  Run with sudo.
# Recorded logs are kept; delete /var/log/power-monitor to drop them too.
set -euo pipefail

if [ "${EUID}" -ne 0 ]; then
    echo "uninstall.sh: needs root, run: sudo $0" >&2
    exit 1
fi

systemctl disable --now power-monitor.service 2>/dev/null || true
rm -f /etc/systemd/system/power-monitor.service
rm -f /usr/local/sbin/power-monitor
systemctl daemon-reload
echo "power-monitor removed (logs kept in /var/log/power-monitor)."
