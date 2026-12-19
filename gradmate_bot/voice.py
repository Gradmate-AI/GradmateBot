"""Local speech: Kokoro for voice-over, Whisper for transcribing uploaded clips. Both run on the CPU."""
import re
import subprocess
from functools import lru_cache
from pathlib import Path

import numpy as np
import soundfile as sf

from .config import CFG, ROOT


BRAND = re.compile(r"\bgrad(e|uate)?[- ]?(mate|made|bed|maid|meet|met)\b", re.I)


@lru_cache(1)
def _kokoro():
    from kokoro_onnx import Kokoro
    d = ROOT / "models/kokoro"
    return Kokoro(str(d / "kokoro-v1.0.onnx"), str(d / "voices-v1.0.bin"))


def speak(text: str, out: Path) -> float:
    """Write a WAV and return its length in seconds."""
    text = re.sub(r"\bgradmate\.ai\b", "gradmate dot A I", text, flags=re.I)
    text = re.sub(r"\bPh\.?D\.?\b", "P H D", text)
    text = re.sub(r"[^\w\s.,!?;:'’\"“”()&%$€£/-]", " ", text)
    v = CFG["voice"]
    audio, sr = _kokoro().create(text.strip(), voice=v, speed=1.05, lang="en-gb" if v[0] == "b" else "en-us")
    audio = np.asarray(audio, dtype="float32")
    sf.write(str(out), audio, sr)
    return len(audio) / sr


def chunks(text: str, seconds: float, start=0.0, size=4) -> list[tuple[float, float, str]]:
    """Split a spoken line into short captions, timed by length."""
    words, groups, cur = text.split(), [], []
    for w in words:
        cur.append(w)
        if len(cur) >= size or (w[-1] in ".!?,:;" and len(cur) > 1):
            groups.append(" ".join(cur))
            cur = []
    if cur:
        groups.append(" ".join(cur))
    total = sum(len(g) + 2 for g in groups) or 1
    out, t = [], start
    for g in groups:
        d = seconds * (len(g) + 2) / total
        out.append((t, t + d, g))
        t += d
    return out


def transcribe(path: Path) -> tuple[str, list[tuple[float, float, str]]]:
    from faster_whisper import WhisperModel
    model = WhisperModel(str(ROOT / "models/whisper-small.en"), device="cpu", compute_type="int8", local_files_only=True)
    from .video import FF
    raw = subprocess.run([FF, "-loglevel", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"], capture_output=True)
    audio = np.frombuffer(raw.stdout, dtype="float32")
    if audio.size < 1600:            # silent or no audio track
        return "", []
    segs, _ = model.transcribe(audio, word_timestamps=True, vad_filter=True, hotwords="GradMate AI, Atlas, IELTS, SOP")
    words = [w for s in segs for w in s.words]
    for w in words:                  # the brand name is the one word that must be right
        w.word = BRAND.sub("GradMate", w.word)
    caps, cur = [], []
    for i, w in enumerate(words):
        cur.append(w)
        gap = i + 1 < len(words) and words[i + 1].start - w.end > 0.6
        if len(cur) >= 4 or gap or w.word.strip()[-1:] in ".!?":
            caps.append((cur[0].start, cur[-1].end, "".join(x.word for x in cur).strip()))
            cur = []
    if cur:
        caps.append((cur[0].start, cur[-1].end, "".join(x.word for x in cur).strip()))
    return "".join(w.word for w in words).strip(), caps
