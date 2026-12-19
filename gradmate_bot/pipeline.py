"""Makes and revises posts. One job at a time, because the GPU is shared."""
import asyncio
import logging
import random
import shutil
from pathlib import Path

from . import cards, comfy, content, video, voice
from .config import MEDIA

log = logging.getLogger("pipeline")
GPU = asyncio.Lock()
GAP = 0.35      # pause after each spoken line


def folder(item) -> Path:
    d = MEDIA / str(item["id"])
    d.mkdir(parents=True, exist_ok=True)
    return d


def default_format(kind):
    return content.DEFAULT_FORMAT.get(kind, "image")


async def make(db, item_id, *, progress=None) -> dict:
    """Fill an item that is in 'making'. On success it moves to 'review'; on failure to 'failed', then raises."""
    async def say(t):
        if progress:
            await progress(t)

    item = db.get(item_id)
    try:
        async with GPU:
            data, parent = dict(item["data"] or {}), item["parent_id"] and db.get(item["parent_id"])
            mode = data.get("mode")                # None | words | look | all | format | topic
            note = data.get("note")
            if "topic" not in data:
                await say("Choosing a topic")
                key, topic = await content.pick(item["kind"], db, data.get("choice"))
                if item["kind"] == "mentor":       # keep binary out of the database
                    photo = topic["mentor"].pop("photo")
                    if photo:
                        (folder(item) / "mentor.img").write_bytes(photo)
                data["topic"] = topic
                item = db.update(item_id, source_key=key, data=data)
            d = folder(item)
            if parent:                             # reuse what the change does not touch
                names = ["mentor.img", "source.mp4"] + ([] if mode in ("look", "all") else ["still.png", "background.png", "clip1.mp4", "clip2.mp4"])
                for n in names:
                    if (folder(parent) / n).exists():
                        shutil.copy(folder(parent) / n, d / n)
            if item["kind"] == "ad" and not (d / "source.mp4").exists():
                (d / "source.mp4").hardlink_to(data["topic"]["ad"]["file"])
            if item["kind"] == "ad" and not data["topic"]["ad"]["transcript"]:
                await say("Listening to the ad")
                data["topic"]["ad"]["transcript"] = (await asyncio.to_thread(voice.transcribe, d / "source.mp4"))[0]
            if item["kind"] == "clip" and "transcript" not in data["topic"]:
                await say("Listening to the clip")
                data["topic"]["transcript"], data["caps"] = await asyncio.to_thread(voice.transcribe, d / "source.mp4")

            script = data.get("script")
            if not script or mode in ("words", "all"):
                await say("Writing")
                new = await content.write(item["kind"], data["topic"], note=note, prev=script, keep_picture=mode == "words")
                if script and mode == "words":      # new words, same pictures
                    for k in ("background",):
                        if k in script:
                            new[k] = script[k]
                    if script.get("scene") and new.get("scene"):
                        new["scene"] |= {k: script["scene"][k] for k in content.SCENE}
                script = new
            elif mode == "look":
                await say("Rethinking the picture")
                script = await new_look(script, note)
            data["script"] = script
            item = db.update(item_id, data=data, title=script["title"], caption=script["caption"])
            if item["kind"] == "ad":                # finished work is published exactly as it is
                db.move(item_id, "review", media=[str(d / "source.mp4")])
                return db.get(item_id)
            media = await (make_clip if item["kind"] == "clip" else render)(item, script, d, say)
        db.move(item_id, "review", media=[str(p) for p in media])
        return db.get(item_id)
    except Exception as e:
        db.move(item_id, "failed", error=str(e)[:500])
        raise


async def new_look(script, note):
    from .llm import ask_json, obj
    script = dict(script)
    if script.get("scene"):
        s = script["scene"]
        o = await ask_json(f"""Redesign the picture for this short video. Keep the idea "{s['word']}" and the spoken lines {s['say']}.
Current picture: {s['image_prompt']}
{'The team asked: ' + note if note else 'Choose a clearly different setting, character and style.'}

{content.SCENE_HELP}
{content.ART}""", obj(**content.SCENE))
        script["scene"] = s | o
    elif script.get("background"):
        o = await ask_json(f"""Write a different picture for the same topic. Current one: {script['background']}
{'The team asked: ' + note if note else ''}
{content.ART}""", obj(background=str))
        script["background"] = o["background"]
    else:
        raise ValueError("This post uses a text card with no generated picture, so there is nothing to redraw.")
    return script


async def render(item, script, d, say) -> list[Path]:
    fmt, scene = item["format"], script.get("scene")
    assets, jobs = {}, False
    if (d / "mentor.img").exists():
        assets["mentor"] = (d / "mentor.img").read_bytes()
    if script.get("background"):
        if not (d / "background.png").exists():
            await say("Painting the picture")
            await comfy.image(script["background"], d / "background.png", w=1280, h=1024)
            jobs = True
        assets["background"] = (d / "background.png").read_bytes()
    if scene:
        if not (d / "still.png").exists():
            await say("Painting the first frame")
            await comfy.image(scene["image_prompt"], d / "still.png")
            jobs = True
        if fmt == "video" and not (d / "clip2.mp4").exists():
            await say("Animating, part 1 of 2")
            await comfy.animate(d / "still.png", scene["motion"], d / "clip1.mp4")
            await say("Animating, part 2 of 2")
            video.last_frame(d / "clip1.mp4", d / "frame.png")
            await comfy.animate(d / "frame.png", scene["twist"], d / "clip2.mp4")
            jobs = True
        assets["still"] = (d / "still.png").read_bytes()
    if jobs:
        await comfy.free_memory()

    slides = script["slides"]
    if fmt == "image":
        slides = slides[: script.get("image_slides", len(slides))]
    await say("Laying out the slides")
    imgs = await cards.render(slides, fmt, d, assets) if slides else []
    if fmt == "image":
        if scene:
            imgs.insert(0, await cards.overlay(scene["word"], (d / "still.png").read_bytes(), cards.SIZES["image"], d / "scene.png"))
        return imgs[:10]

    await say("Recording the voice and editing")
    return [await asyncio.to_thread(edit, d, script, imgs)]


def edit(d: Path, script, imgs) -> Path:
    plan = []                                      # (picture or clip, spoken line, extra hold, overlay)
    scene = script.get("scene")
    if scene:
        ov = asyncio.run(cards.overlay(scene["word"], None, (video.W, video.H), d / "word.png"))
        plan += [(d / "clip1.mp4", scene["say"][0], 0, None), (d / "clip2.mp4", scene["say"][1], 0, ov)]
    plan += [(img, s.get("say") or "", s.get("hold", 0), None) for img, s in zip(imgs, script["slides"])]
    segs, voices, caps, t = [], [], [], 0.0
    for i, (src, line, hold, ov) in enumerate(plan):
        secs = 0.0
        if line:
            wav = d / f"say{i}.wav"
            secs = voice.speak(line, wav)
            voices.append((wav, t + 0.1))
            if src.suffix == ".mp4":               # slides already show their text
                caps += voice.chunks(line, secs, t + 0.1)
        length = max(secs + 0.1 + GAP + hold, 5.0 if src.suffix == ".mp4" else 2.2)
        out = d / f"seg{i}.mp4"
        # The word lands near the end of the joke, below the captions' reading time.
        video.segment(src, length, out, ov, max(length - 2.0, 0))
        segs.append((out, length))
        t += length
    if scene:                                      # do not cover the word reveal with captions
        reveal = segs[0][1] + segs[1][1] - 2.0
        caps = [(a, min(b, reveal), x) for a, b, x in caps if a < reveal]
    video.assemble(segs, voices, caps, d / "video.mp4", d)
    for p in [*d.glob("seg*.mp4"), *d.glob("say*.wav")]:
        p.unlink()
    return d / "video.mp4"


async def make_clip(item, script, d, say) -> list[Path]:
    await say("Captioning and branding your clip")
    end = (await cards.render(script["slides"], "video", d))[0]
    banner = await cards.overlay(script["banner"], None, (video.W, 620), d / "banner.png")
    caps = [tuple(c) for c in item["data"].get("caps", [])]
    await asyncio.to_thread(video.brand_clip, d / "source.mp4", banner, caps, end, d / "video.mp4", d)
    return [d / "video.mp4"]


def branch(db, item, mode, note=None) -> dict:
    """Create the next version of a draft. The old one stays available under Versions."""
    data = {k: v for k, v in item["data"].items() if k != "note"}
    kind, fmt = item["kind"], item["format"]
    if mode == "topic":
        data = {}
    elif mode == "format":
        if kind in content.VIDEO_ONLY:
            raise ValueError("This one stays a video.")
        fmt = "image" if fmt == "video" else "video"
    data["mode"] = mode
    if note:
        data["note"] = note
    return db.create(kind, fmt, parent=item, data=data, source_key=None if mode == "topic" else item["source_key"])
