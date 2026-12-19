#!/usr/bin/env bash
# Full setup on a new machine. Safe to run again. Needs Ollama installed and about 60 GB of disk.
set -euo pipefail
cd "$(dirname "$0")/.."
[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install -q -r requirements.txt
.venv/bin/python -m playwright install chromium
./scripts/setup_comfyui.sh
./scripts/download_models.sh
.venv/bin/python -W ignore scripts/setup_assets.py
ollama pull "$(.venv/bin/python -c 'import yaml;print(yaml.safe_load(open("config.yaml"))["llm"]["model"])')"
[ -f .env ] || { (umask 077; cp .env.example .env); echo "Created .env; fill it in."; }
.venv/bin/python -W ignore -m gradmate_bot doctor
