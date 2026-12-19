#!/usr/bin/env bash
# Installs ComfyUI into vendor/ComfyUI with its own venv (CUDA 12.8 wheels for Blackwell).
set -euo pipefail
cd "$(dirname "$0")/.."
[ -d vendor/ComfyUI ] || git clone --depth 1 https://github.com/comfyanonymous/ComfyUI vendor/ComfyUI
cd vendor/ComfyUI
[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q torch torchvision torchaudio --index-url https://download.pytorch.org/whl/cu128
.venv/bin/pip install -q -r requirements.txt
echo "ComfyUI ready"
