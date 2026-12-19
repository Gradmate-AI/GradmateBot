"""python -m gradmate_bot bot | make <kind> [--format image|video] [--choice TEXT] | doctor"""
import argparse
import asyncio
import logging

from . import comfy, content, pipeline, publisher
from .config import CFG, ROOT, env, require_local
from .db import DB


async def make(a):
    db = DB()
    item = db.create(a.kind, a.format or pipeline.default_format(a.kind), data={"choice": a.choice})

    async def progress(t):
        print(f"  {t}…", flush=True)
    try:
        item = await pipeline.make(db, item["id"], progress=progress)
    finally:
        comfy.stop()
    print(f"\n{item['title']}\n\n{item['caption']}\n\n" + "\n".join(item["media"]))


async def doctor():
    import httpx
    ok = lambda good, text: print(("OK    " if good else "TODO  ") + text)
    try:
        async with httpx.AsyncClient(timeout=5) as c:
            names = [m["name"] for m in (await c.get(require_local(CFG["llm"]["url"]) + "/api/tags")).json()["models"]]
        ok(CFG["llm"]["model"] in names, f"Text model {CFG['llm']['model']} (Ollama)")
    except httpx.HTTPError:
        ok(False, "Ollama is not running")
    m = comfy.HOME / "models"
    files = ["diffusion_models/z_image_turbo_bf16", "text_encoders/qwen_3_4b", "vae/ae", "diffusion_models/wan2.2_i2v_high_noise_14B_fp8_scaled",
             "diffusion_models/wan2.2_i2v_low_noise_14B_fp8_scaled", "loras/wan2.2_i2v_lightx2v_4steps_lora_v1_high_noise",
             "loras/wan2.2_i2v_lightx2v_4steps_lora_v1_low_noise", "text_encoders/umt5_xxl_fp8_e4m3fn_scaled", "vae/wan_2.1_vae"]
    ok(all((m / f"{f}.safetensors").exists() for f in files), "Image and video models (scripts/download_models.sh)")
    ok((ROOT / "models/kokoro/voices-v1.0.bin").exists() and (ROOT / "models/whisper-small.en/model.bin").exists(), "Voice and transcription models")
    ok(bool(env("DISCORD_TOKEN") and env("DISCORD_CHANNEL_ID")), "Discord token and channel in .env")
    if publisher.configured():
        try:
            accs = await publisher.accounts()
            ok(bool(accs), "Postiz accounts: " + (", ".join(f"{a['name']} ({a['identifier']})" for a in accs) or "none connected yet"))
        except Exception as e:
            ok(False, f"Postiz does not answer: {e}")
    else:
        ok(False, "Postiz is not connected (POSTIZ_API_KEY in .env)")


def main():
    p = argparse.ArgumentParser(prog="gradmate_bot")
    s = p.add_subparsers(dest="cmd", required=True)
    s.add_parser("bot", help="run the Discord studio")
    s.add_parser("doctor", help="check the setup")
    mk = s.add_parser("make", help="make one post from the command line; nothing is published")
    mk.add_argument("kind", choices=[k for k in content.KINDS if k != "clip"])
    mk.add_argument("--format", choices=["image", "video"])
    mk.add_argument("--choice")
    a = p.parse_args()
    if a.cmd == "bot":
        from .bot import run
        run()
    else:
        logging.basicConfig(level=logging.WARNING)
        asyncio.run(make(a) if a.cmd == "make" else doctor())


main()
