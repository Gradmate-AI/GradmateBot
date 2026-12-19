"""Settings: config.yaml for behaviour, .env for secrets."""
import ipaddress
import os
import socket
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
MEDIA = DATA / "media"
CLIPS = DATA / "clips"
ADS = DATA / "ads"
ASSETS = ROOT / "assets"
for _d in (DATA, MEDIA, CLIPS, ADS):
    _d.mkdir(parents=True, exist_ok=True)

load_dotenv(ROOT / ".env")
CFG = yaml.safe_load((ROOT / "config.yaml").read_text())
TZ = ZoneInfo(CFG["timezone"])
SITE = CFG["site"].rstrip("/")


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def require_local(url: str) -> str:
    """Models run on this machine only. Refuse any model endpoint that is not loopback."""
    host = urlparse(url).hostname or ""
    try:
        addresses = {info[4][0] for info in socket.getaddrinfo(host, None)}
    except socket.gaierror as e:
        raise RuntimeError(f"Model endpoint {url!r} does not resolve") from e
    if not addresses or not all(ipaddress.ip_address(a).is_loopback for a in addresses):
        raise RuntimeError(f"Model endpoint {url!r} is not on this machine; only local models are allowed")
    return url.rstrip("/")
