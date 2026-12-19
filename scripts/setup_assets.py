"""Local data that is not in the repo: dictionary, speech recognition, and a fixed-weight caption font."""
from pathlib import Path

import nltk
from faster_whisper import download_model
from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import instantiateVariableFont

root = Path(__file__).resolve().parent.parent
if not (root / "models/nltk/corpora/wordnet.zip").exists() and not nltk.download("wordnet", download_dir=str(root / "models/nltk"), quiet=True):
    raise SystemExit("WordNet download failed")
if not (root / "models/whisper-small.en/model.bin").exists():
    download_model("small.en", output_dir=str(root / "models/whisper-small.en"))
font = instantiateVariableFont(TTFont(root / "assets/fonts/Inter.ttf"), {"wght": 800, "opsz": 32})
for n in font["name"].names:
    if n.nameID in (1, 4, 16):
        n.string = "GradCaption"
    elif n.nameID in (2, 17):
        n.string = "Regular"
    elif n.nameID == 6:
        n.string = "GradCaption-Regular"
font.save(root / "assets/fonts/GradCaption.ttf")
print("Assets ready")
