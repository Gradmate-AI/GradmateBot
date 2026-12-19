"""Image and video generation through a local ComfyUI."""
import asyncio
import random
import subprocess
import uuid
from pathlib import Path

import httpx

from .config import CFG, DATA, ROOT, require_local

HOME = ROOT / "vendor" / "ComfyUI"
_proc = None


def url() -> str:
    return require_local(CFG["comfy"]["url"])


async def alive() -> bool:
    try:
        async with httpx.AsyncClient(timeout=3) as c:
            return (await c.get(f"{url()}/system_stats")).status_code == 200
    except httpx.HTTPError:
        return False


async def ensure_running():
    global _proc
    if await alive():
        return
    if not CFG["comfy"].get("autostart"):
        raise RuntimeError("ComfyUI is not running")
    if _proc is None or _proc.poll() is not None:
        log = open(DATA / "comfyui.log", "ab")
        _proc = subprocess.Popen([str(HOME / ".venv/bin/python"), "main.py", "--listen", "127.0.0.1", "--port", url().rsplit(":", 1)[1],
                                  "--disable-api-nodes"], cwd=HOME, stdout=log, stderr=log)
    for _ in range(180):
        if await alive():
            return
        if _proc.poll() is not None:
            raise RuntimeError("ComfyUI exited while starting; see data/comfyui.log")
        await asyncio.sleep(1)
    raise RuntimeError("ComfyUI did not start within 3 minutes; see data/comfyui.log")


def stop():
    if _proc and _proc.poll() is None:
        _proc.terminate()


async def free_memory():
    """Unload models so the text model has room again."""
    if await alive():
        async with httpx.AsyncClient(timeout=30) as c:
            await c.post(f"{url()}/free", json={"unload_models": True, "free_memory": True})


async def run(graph: dict, out: Path, timeout: int = 1800) -> Path:
    await ensure_running()
    async with httpx.AsyncClient(timeout=120) as c:
        r = await c.post(f"{url()}/prompt", json={"prompt": graph, "client_id": uuid.uuid4().hex})
        if r.status_code != 200:
            raise RuntimeError(f"ComfyUI rejected the workflow: {r.text[:500]}")
        pid = r.json()["prompt_id"]
        for _ in range(timeout):
            hist = (await c.get(f"{url()}/history/{pid}")).json().get(pid)
            if hist:
                break
            await asyncio.sleep(1)
        else:
            await c.post(f"{url()}/interrupt")
            raise RuntimeError("Generation timed out")
        if hist["status"]["status_str"] != "success":
            errs = [m[1].get("exception_message", "") for m in hist["status"]["messages"] if m[0] == "execution_error"]
            raise RuntimeError(f"Generation failed: {' '.join(errs)[:400] or 'unknown error'}")
        for node in hist["outputs"].values():
            for f in node.get("images", []) + node.get("videos", []) + node.get("gifs", []):
                data = await c.get(f"{url()}/view", params={k: f[k] for k in ("filename", "subfolder", "type")})
                data.raise_for_status()
                out.write_bytes(data.content)
                return out
    raise RuntimeError("ComfyUI finished but returned no file")


def _n(cls, **inputs):
    return {"class_type": cls, "inputs": inputs}


def image_graph(prompt, w, h, seed):
    return {
        "unet": _n("UNETLoader", unet_name="z_image_turbo_bf16.safetensors", weight_dtype="default"),
        "clip": _n("CLIPLoader", clip_name="qwen_3_4b.safetensors", type="lumina2"),
        "vae": _n("VAELoader", vae_name="ae.safetensors"),
        "shift": _n("ModelSamplingAuraFlow", model=["unet", 0], shift=3.0),
        "pos": _n("CLIPTextEncode", clip=["clip", 0], text=prompt),
        "neg": _n("ConditioningZeroOut", conditioning=["pos", 0]),
        "lat": _n("EmptySD3LatentImage", width=w, height=h, batch_size=1),
        "ks": _n("KSampler", model=["shift", 0], positive=["pos", 0], negative=["neg", 0], latent_image=["lat", 0],
                 seed=seed, steps=9, cfg=1.0, sampler_name="res_multistep", scheduler="simple", denoise=1.0),
        "dec": _n("VAEDecode", samples=["ks", 0], vae=["vae", 0]),
        "save": _n("SaveImage", images=["dec", 0], filename_prefix="gradmate/img"),
    }


NEG = ("overexposed, static, blurry, subtitles, text, watermark, worst quality, low quality, jpeg artifacts, deformed, "
       "extra fingers, bad hands, bad face, fused fingers, still picture, three legs")


def video_graph(image_name, prompt, w, h, frames, seed):
    g = {
        "clip": _n("CLIPLoader", clip_name="umt5_xxl_fp8_e4m3fn_scaled.safetensors", type="wan"),
        "vae": _n("VAELoader", vae_name="wan_2.1_vae.safetensors"),
        "img": _n("LoadImage", image=image_name),
        "pos": _n("CLIPTextEncode", clip=["clip", 0], text=prompt),
        "neg": _n("CLIPTextEncode", clip=["clip", 0], text=NEG),
        "i2v": _n("WanImageToVideo", positive=["pos", 0], negative=["neg", 0], vae=["vae", 0], start_image=["img", 0],
                  width=w, height=h, length=frames, batch_size=1),
    }
    for part in ("high", "low"):
        g[f"u{part}"] = _n("UNETLoader", unet_name=f"wan2.2_i2v_{part}_noise_14B_fp8_scaled.safetensors", weight_dtype="default")
        g[f"l{part}"] = _n("LoraLoaderModelOnly", model=[f"u{part}", 0], strength_model=1.0,
                           lora_name=f"wan2.2_i2v_lightx2v_4steps_lora_v1_{part}_noise.safetensors")
        g[f"s{part}"] = _n("ModelSamplingSD3", model=[f"l{part}", 0], shift=5.0)
    common = dict(positive=["i2v", 0], negative=["i2v", 1], steps=4, cfg=1.0, sampler_name="euler", scheduler="simple", noise_seed=seed)
    g["k1"] = _n("KSamplerAdvanced", model=["shigh", 0], latent_image=["i2v", 2], add_noise="enable",
                 start_at_step=0, end_at_step=2, return_with_leftover_noise="enable", **common)
    g["k2"] = _n("KSamplerAdvanced", model=["slow", 0], latent_image=["k1", 0], add_noise="disable",
                 start_at_step=2, end_at_step=4, return_with_leftover_noise="disable", **common)
    g["dec"] = _n("VAEDecode", samples=["k2", 0], vae=["vae", 0])
    g["vid"] = _n("CreateVideo", images=["dec", 0], fps=16.0)
    g["save"] = _n("SaveVideo", video=["vid", 0], filename_prefix="gradmate/vid", format="mp4", codec="h264")
    return g


async def image(prompt: str, out: Path, w=864, h=1536, seed=None) -> Path:
    return await run(image_graph(prompt, w, h, seed if seed is not None else random.getrandbits(48)), out)


async def animate(still: Path, prompt: str, out: Path, w=720, h=1280, frames=81, seed=None) -> Path:
    await ensure_running()
    async with httpx.AsyncClient(timeout=60) as c:
        r = await c.post(f"{url()}/upload/image", files={"image": (f"{uuid.uuid4().hex}.png", still.read_bytes(), "image/png")})
        r.raise_for_status()
    return await run(video_graph(r.json()["name"], prompt, w, h, frames, seed if seed is not None else random.getrandbits(48)), out)
