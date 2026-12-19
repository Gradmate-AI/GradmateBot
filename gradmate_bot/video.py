"""Deterministic video assembly with ffmpeg: segments, voice-over, burned-in captions, music."""
import re
import subprocess
from pathlib import Path

import imageio_ffmpeg

from .config import ASSETS

FF = imageio_ffmpeg.get_ffmpeg_exe()
W, H, FPS = 1080, 1920, 30


def ff(*args):
    r = subprocess.run([FF, "-y", "-hide_banner", "-loglevel", "error", *map(str, args)], capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(f"ffmpeg failed: {r.stderr.strip()[-500:]}")


def probe(path) -> dict:
    err = subprocess.run([FF, "-hide_banner", "-i", str(path)], capture_output=True, text=True).stderr
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", err)
    if not m or "Video:" not in err:
        raise ValueError("That file is not a readable video.")
    hdr = "bt2020" in err and ("arib-std-b67" in err or "smpte2084" in err)
    return {"hdr": hdr, "seconds": int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]), "audio": "Audio:" in err}


def last_frame(video: Path, out: Path):
    ff("-sseof", "-0.2", "-i", video, "-update", "1", "-frames:v", "1", out)
    return out


ENC = ["-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p", "-r", str(FPS)]


def segment(src: Path, seconds: float, out: Path, overlay: Path | None = None, overlay_at: float = 0):
    """One silent segment of exact length from a still (slow push-in) or a clip (slowed a little, then held)."""
    if src.suffix == ".png":
        frames = round(seconds * FPS)
        inp = ["-i", src]
        vf = f"[0:v]scale={W * 2}:{H * 2},zoompan=z='1+0.03*on/{frames}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={W}x{H}:fps={FPS}[v]"
    else:
        slow = min(max(seconds / probe(src)["seconds"], 1), 1.5)
        inp = ["-i", src]
        vf = (f"[0:v]setpts={slow:.4f}*PTS,fps={FPS},scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos,crop={W}:{H},"
              f"tpad=stop_mode=clone:stop_duration=60[v]")
    last = "[v]"
    if overlay:
        inp += ["-i", overlay]
        vf += f";[v][1:v]overlay=0:0:enable='gte(t,{overlay_at:.2f})'[o]"
        last = "[o]"
    ff(*inp, "-filter_complex", vf, "-map", last, "-t", f"{seconds:.3f}", *ENC, out)


def ts(t):
    cs = round(max(t, 0) * 100)
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def write_ass(caps, path: Path, margin_v=430):
    def clean(s):
        """Upper case with the last word in brand orange, like the team's own ads."""
        words = re.sub(r"[{}\\\n]", " ", s).upper().split()
        return " ".join(words[:-1] + ["{\\c&H1E81F2&}" + words[-1]]) if words else ""

    path.write_text(f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, OutlineColour, BackColour, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV
Style: C,GradCaption,78,&H00FFFFFF,&H000E1315,&H00000000,1,7,0,2,90,90,{margin_v}

[Events]
Format: Layer, Start, End, Style, Text
""" + "".join(f"Dialogue: 0,{ts(a)},{ts(b)},C,{clean(t)}\n" for a, b, t in caps))
    return path


def sub_filter(ass: Path):
    esc = lambda p: str(p).replace("\\", "/").replace(":", r"\:").replace("'", r"\'")
    return f"ass='{esc(ass)}':fontsdir='{esc(ASSETS / 'fonts')}'"


def music_file() -> Path | None:
    files = sorted(p for p in (ASSETS / "music").glob("*") if p.suffix in (".mp3", ".wav", ".m4a")) if (ASSETS / "music").exists() else []
    if not files:
        return None
    import random
    return random.choice(files)


def assemble(segs: list[tuple[Path, float]], voices: list[tuple[Path, float]], caps, out: Path, work: Path):
    """segs: (clip, seconds) in order. voices: (wav, start). caps: (start, end, text)."""
    lst = work / "list.txt"
    lst.write_text("".join(f"file '{p}'\n" for p, _ in segs))
    total = sum(s for _, s in segs)
    ass = write_ass(caps, work / "caps.ass")
    inp = ["-f", "concat", "-safe", "0", "-i", lst]
    fc, labels = [f"[0:v]{sub_filter(ass)}[v]"], []
    for i, (wav, at) in enumerate(voices, 1):
        inp += ["-i", wav]
        fc.append(f"[{i}:a]aresample=48000,adelay={int(at * 1000)}:all=1[a{i}]")
        labels.append(f"[a{i}]")
    inp += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
    labels.append(f"[{len(voices) + 1}:a]")
    music = music_file()
    if music:
        inp += ["-stream_loop", "-1", "-i", music]
        fc.append(f"[{len(voices) + 2}:a]aresample=48000,volume=0.12,afade=t=out:st={max(total - 1.5, 0):.2f}:d=1.5[m]")
        labels.append("[m]")
    fc.append(f"{''.join(labels)}amix=inputs={len(labels)}:normalize=0:duration=longest,loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[a]")
    ff(*inp, "-filter_complex", ";".join(fc), "-map", "[v]", "-map", "[a]", "-t", f"{total:.3f}", *ENC,
       "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", out)


def brand_clip(src: Path, banner: Path, caps, endcard: Path, out: Path, work: Path, max_seconds=90):
    """Uploaded footage -> vertical, captioned, with a banner and end card. The footage itself is not altered."""
    info = probe(src)
    secs = min(info["seconds"], max_seconds)
    ass = write_ass(caps, work / "caps.ass")
    # iPhone HDR (HLG) is made to be shown as-is on normal screens. Tone-mapping it visibly changed skin tones, so only the matrix and tags change.
    tone = ("scale=in_color_matrix=bt2020:out_color_matrix=bt709,format=yuv420p,setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709,"
            if info["hdr"] else "")
    fc = (f"[0:v]{tone}split[a][b];[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur=30:3,eq=brightness=-0.12[bg];"
          f"[b]scale={W}:{H}:force_original_aspect_ratio=decrease[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2,fps={FPS},setsar=1[base];"
          f"[base][1:v]overlay=0:0:enable='lt(t,4)',{sub_filter(ass)}[v1];"
          f"[2:v]scale={W}:{H},fps={FPS},setsar=1[v2];[v1][v2]concat=n=2:v=1:a=0[v];"
          + (f"[0:a]atrim=0:{secs},loudnorm=I=-14:TP=-1.5,aresample=48000,apad" if info["audio"] else "anullsrc=r=48000:cl=stereo") + "[a1]")
    ff("-t", secs, "-i", src, "-i", banner, "-loop", "1", "-t", "2.2", "-i", endcard, "-filter_complex", fc, "-map", "[v]", "-map", "[a1]",
       "-t", f"{secs + 2.2:.3f}", *ENC, "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", out)


def fit_size(src: Path, limit: int, out: Path) -> Path:
    """A copy small enough for Discord. Returns src itself when it already fits."""
    if src.stat().st_size <= limit:
        return src
    secs = probe(src)["seconds"]
    kbps = int(limit * 8 / secs / 1000 * 0.9) - 96
    if kbps < 150:
        raise ValueError("too long to preview in Discord")
    ff("-i", src, "-vf", "scale=720:-2", "-c:v", "libx264", "-preset", "medium", "-b:v", f"{kbps}k", "-maxrate", f"{kbps}k", "-bufsize", f"{kbps * 2}k",
       "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", out)
    if out.stat().st_size > limit:
        raise ValueError("too large to preview in Discord")
    return out
