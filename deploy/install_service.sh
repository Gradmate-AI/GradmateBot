#!/usr/bin/env bash
# Runs the bot as a user service that restarts on failure and on boot.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p ~/.config/systemd/user
cat > ~/.config/systemd/user/gradmate-studio.service <<UNIT
[Unit]
Description=GradMate content studio (Discord bot)
After=network-online.target

[Service]
WorkingDirectory=$PWD
ExecStart=$PWD/.venv/bin/python -W ignore -m gradmate_bot bot
Restart=on-failure
RestartSec=15

[Install]
WantedBy=default.target
UNIT
systemctl --user daemon-reload
systemctl --user enable --now gradmate-studio
loginctl enable-linger "$USER" || echo "To keep it running after logout: sudo loginctl enable-linger $USER"
echo "Logs: journalctl --user -u gradmate-studio -f"
