"""Load VideoEditor.zip into the studio: finished ads to data/ads, raw footage to "My clips". Safe to run again."""
import hashlib
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from gradmate_bot.config import ADS, CLIPS  # noqa: E402
from gradmate_bot.db import DB  # noqa: E402

lib = ROOT / "data/videoeditor"
subprocess.run([sys.executable, "-I", str(ROOT / "scripts/extract_media.py"), str(ROOT / "VideoEditor.zip"), str(lib)], check=True)

for p in sorted(lib.glob("*/gradmate_*")):
    if p.suffix in (".mp4", ".srt") and not (ADS / p.name).exists():
        shutil.copy(p, ADS / p.name)
        print("ad", p.name)

# The team's own recordings. Other downloads in the folders (TikTok, film and stock clips) are left out on purpose.
RAW = {"1/2.mov": "Presenter in a library, introducing GradMate", "2/3.mov": "Phone screen recording: IELTS practice on GradMate",
       "3/GradmateAI.mov": "Presenter to camera: GradMate as your academic bestie", "6/GradmateAI (1).mov": "Presenter to camera: grad school applications are stressful"}
db, seen = DB(), set()
for name, note in RAW.items():
    p = lib / name
    if not p.exists():
        continue
    with open(p, "rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()[:16]
    dst = CLIPS / f"lib-{digest}{p.suffix}"
    if digest in seen or db.q("SELECT 1 FROM clips WHERE path=?", str(dst)):
        continue
    seen.add(digest)
    if not dst.exists():
        shutil.copy(p, dst)
    db.x("INSERT INTO clips(path,note,author,created_at) VALUES(?,?,?,?)", str(dst), note, "VideoEditor.zip", datetime.now(timezone.utc).isoformat(timespec="seconds"))
    print("clip", note)
