#!/usr/bin/env bash
# Install power-monitor as a *user* systemd service (no root, nothing outside
# $HOME).  Run it from your own shell:
#
#   ./install-user.sh
#
# Data:  ~/.local/state/power-monitor/
# Bin:   ~/.local/bin/power-monitor
# Unit:  ~/.config/systemd/user/power-monitor.service
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN="$HOME/.local/bin/power-monitor"
UNIT_DIR="$HOME/.config/systemd/user"
STATE="$HOME/.local/state/power-monitor"

mkdir -p "$HOME/.local/bin" "$UNIT_DIR" "$STATE"
install -m 0755 "$DIR/power-monitor.py" "$BIN"

cat > "$UNIT_DIR/power-monitor.service" <<EOF
[Unit]
Description=power-monitor - evidence collector for power/performance anomalies
After=default.target

[Service]
Type=simple
ExecStart=$BIN --outdir $STATE --interval 2
Restart=always
RestartSec=5
Nice=10

[Install]
WantedBy=default.target
EOF

systemctl --user daemon-reload
systemctl --user enable power-monitor.service
systemctl --user restart power-monitor.service
sleep 2

systemctl --user --no-pager --full status power-monitor.service | sed -n '1,12p'
echo
"$BIN" --outdir "$STATE" status || true
echo
echo "logs   : $STATE/"
echo "mark   : $BIN --outdir $STATE mark \"卡了\""
echo "report : $BIN --outdir $STATE report --hours 24"
