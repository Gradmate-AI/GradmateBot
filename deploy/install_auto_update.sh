#!/usr/bin/env bash
# Checks GitHub every minute and installs new commits from main. Remove with:
#   systemctl --user disable --now gradmate-update.timer
set -euo pipefail
cd "$(dirname "$0")/.."
D=~/.config/systemd/user; mkdir -p $D
cat > $D/gradmate-update.service <<UNIT
[Unit]
Description=Install new commits of GradMate Studio from GitHub

[Service]
Type=oneshot
WorkingDirectory=$PWD
Environment=GIT_TERMINAL_PROMPT=0
ExecStart=$PWD/.venv/bin/python deploy/auto_update.py
TimeoutStartSec=30min
UNIT
cat > $D/gradmate-update.timer <<UNIT
[Unit]
Description=Check GitHub for GradMate Studio updates every minute

[Timer]
OnActiveSec=10s
OnUnitInactiveSec=60s
AccuracySec=5s

[Install]
WantedBy=timers.target
UNIT
systemctl --user daemon-reload
systemctl --user enable --now gradmate-update.timer
echo "Logs: journalctl --user -u gradmate-update -f"
