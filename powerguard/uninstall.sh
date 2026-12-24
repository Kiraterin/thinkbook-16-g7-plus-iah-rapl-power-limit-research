#!/usr/bin/env bash
# Remove a manual install of powerguard.  Run with sudo.
# Arch package users: use "sudo pacman -R thinkbook-rapl-powerguard" instead.
set -euo pipefail

if [ "${EUID}" -ne 0 ]; then
    echo "uninstall.sh: needs root, run: sudo $0" >&2
    exit 1
fi

systemctl disable --now thinkbook-rapl-powerguard.service 2>/dev/null || true
rm -f /usr/lib/systemd/system/thinkbook-rapl-powerguard.service /usr/bin/tbrapl-powerguard
systemctl daemon-reload
echo "tbrapl-powerguard removed."
