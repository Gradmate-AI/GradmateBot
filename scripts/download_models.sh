#!/usr/bin/env bash
# Open-weight models (all Apache-2.0): Z-Image-Turbo for stills, Wan 2.2 14B for image-to-video.
set -euo pipefail
cd "$(dirname "$0")/.."
M=vendor/ComfyUI/models
Z=https://huggingface.co/Comfy-Org/z_image_turbo/resolve/main/split_files
W=https://huggingface.co/Comfy-Org/Wan_2.2_ComfyUI_Repackaged/resolve/main/split_files
W1=https://huggingface.co/Comfy-Org/Wan_2.1_ComfyUI_repackaged/resolve/main/split_files
get() { # url dir
  mkdir -p "$M/$2"; f="$M/$2/$(basename "$1")"
  [ -f "$f" ] && return 0
  curl -fL --retry 5 -C - -sS -o "$f.part" "$1" && mv "$f.part" "$f" && echo "got $f"
}
get $Z/diffusion_models/z_image_turbo_bf16.safetensors diffusion_models &
get $Z/text_encoders/qwen_3_4b.safetensors text_encoders &
get $Z/vae/ae.safetensors vae &
get $W/diffusion_models/wan2.2_i2v_high_noise_14B_fp8_scaled.safetensors diffusion_models &
get $W/diffusion_models/wan2.2_i2v_low_noise_14B_fp8_scaled.safetensors diffusion_models &
get $W/loras/wan2.2_i2v_lightx2v_4steps_lora_v1_high_noise.safetensors loras &
get $W/loras/wan2.2_i2v_lightx2v_4steps_lora_v1_low_noise.safetensors loras &
get $W1/text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors text_encoders &
get $W1/vae/wan_2.1_vae.safetensors vae &
fail=0; for j in $(jobs -p); do wait "$j" || fail=1; done
mkdir -p models/kokoro
K=https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0
for f in kokoro-v1.0.onnx voices-v1.0.bin; do
  [ -f models/kokoro/$f ] || { curl -fL --retry 5 -sS -o models/kokoro/$f.part $K/$f && mv models/kokoro/$f.part models/kokoro/$f; }
done
[ $fail = 0 ] && echo "All models present" || { echo "Some downloads failed"; exit 1; }
