"""Publishing through a self-hosted Postiz (github.com/gitroomhq/postiz-app), which holds the social logins.

Each account is posted to separately and recorded first, so a retry only touches accounts that certainly failed.
"""
import logging
import mimetypes
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

from .config import CFG, env

log = logging.getLogger("publisher")
VIDEO_ONLY = {"youtube"}
NEEDS_MEDIA = {"youtube", "tiktok", "instagram", "instagram-standalone", "pinterest"}
LIMITS = {"x": 270, "bluesky": 290, "threads": 490, "mastodon": 490, "pinterest": 490, "tiktok": 2100, "instagram": 2150, "instagram-standalone": 2150,
          "linkedin": 2950, "linkedin-page": 2950, "youtube": 4900}
SUPPORTED = {"x", "linkedin", "linkedin-page", "facebook", "instagram", "instagram-standalone", "threads", "bluesky", "mastodon", "telegram",
             "youtube", "tiktok"}


def configured() -> bool:
    return bool(env("POSTIZ_API_KEY") and env("POSTIZ_URL"))


def client():
    if not configured():
        raise RuntimeError("Postiz is not connected yet (POSTIZ_API_KEY in .env).")
    return httpx.AsyncClient(base_url=env("POSTIZ_URL").rstrip("/"), headers={"Authorization": env("POSTIZ_API_KEY")}, timeout=300)


async def accounts() -> list[dict]:
    async with client() as c:
        r = await c.get("/integrations")
        r.raise_for_status()
        return [a for a in r.json() if not a.get("disabled")]


def suits(item, acc) -> bool:
    p = acc["identifier"]
    return p in SUPPORTED and not (p in VIDEO_ONLY and item["format"] != "video")


def text_for(platform, item) -> str:
    cap, limit = item["caption"], LIMITS.get(platform, 5000)
    if platform == "youtube":
        cap = cap.replace("<", "").replace(">", "")     # YouTube rejects angle brackets
    if len(cap) <= limit:
        return cap
    # Short networks: opening line, link and as many hashtags as fit.
    link = (re.findall(r"https?://\S+", cap) or ["gradmate.ai"])[0]
    tags = re.findall(r"#\w+", cap)[:3]
    tail = f"\n\n{link}\n{' '.join(tags)}"
    if limit > 1000:
        body = cap[: limit - len(tail) - 1].rsplit(" ", 1)[0]
    else:
        head = cap.split("\n\n")[0]
        body = head if len(head) + len(tail) <= limit else head[: limit - len(tail) - 1].rsplit(" ", 1)[0] + "…"
    return body + tail


def settings_for(platform, item) -> dict:
    ai = bool((item["data"].get("script") or {}).get("ai_media"))
    s = {"__type": platform}
    if platform == "x":
        s |= {"who_can_reply_post": "everyone", "made_with_ai": ai}
    elif platform in ("instagram", "instagram-standalone"):
        s |= {"post_type": "post", "made_with_ai": ai}
    elif platform in ("facebook", "threads"):
        s |= {"made_with_ai": ai}
    elif platform == "youtube":
        title = item["title"].replace("<", "").replace(">", "")
        words = re.findall(r"#(\w+)", item["caption"])[:8]
        s |= {"title": title[:100], "type": CFG["privacy"]["youtube"], "selfDeclaredMadeForKids": "no", "made_with_ai": ai,
              "tags": [{"value": w, "label": w} for w in words]}
    elif platform == "tiktok":
        s |= {"title": item["title"][:90], "privacy_level": CFG["privacy"]["tiktok"], "duet": True, "stitch": True, "comment": True, "autoAddMusic": "no",
              "brand_content_toggle": False, "brand_organic_toggle": True, "video_made_with_ai": ai, "content_posting_method": "DIRECT_POST"}
    return s


async def upload(c, path: Path) -> dict:
    with open(path, "rb") as f:
        r = await c.post("/upload", files={"file": (path.name, f, mimetypes.guess_type(path.name)[0])})
    r.raise_for_status()
    d = r.json()
    return {"id": d["id"], "path": d["path"]}


async def publish(db, item) -> dict:
    """Call with the item already moved to 'publishing'. Returns the item; its status reflects what happened."""
    done = {p["integration_id"]: p["status"] for p in db.pubs(item["id"])}
    try:
        async with client() as c:
            targets = [a for a in await accounts() if (item["targets"] is None or a["id"] in item["targets"]) and suits(item, a)]
            # 'sending' and 'unknown' may already be live, so they are never sent again automatically.
            targets = [a for a in targets if done.get(a["id"]) in (None, "failed")]
            if not targets and not done:
                raise RuntimeError("No connected account accepts this post. Connect accounts in Postiz or change the selection.")
            media = [await upload(c, Path(m)) for m in item["media"]] if targets else []
            for a in targets:
                await _send(db, c, item, a, media)
    except (httpx.HTTPError, RuntimeError, OSError) as e:
        db.move(item["id"], "failed", error=f"Nothing was sent: {e}"[:500])
        return db.get(item["id"])
    settle(db, item["id"])
    return db.get(item["id"])


async def _send(db, c, item, acc, media):
    p = acc["identifier"]
    db.set_pub(item["id"], acc, "sending")
    body = {"type": "now", "date": datetime.now(timezone.utc).isoformat(), "shortLink": False, "tags": [], "posts": [{
        "integration": {"id": acc["id"]}, "value": [{"content": text_for(p, item), "image": media}], "settings": settings_for(p, item)}]}
    try:
        r = await c.post("/posts", json=body)
    except httpx.ConnectError as e:
        return db.set_pub(item["id"], acc, "failed", error=str(e))
    except httpx.HTTPError as e:            # the request may have arrived
        return db.set_pub(item["id"], acc, "unknown", error=f"No clear answer from Postiz ({type(e).__name__}). Check the account before retrying.")
    if r.status_code in (200, 201):
        try:
            pid = r.json()[0]["postId"]
        except (ValueError, KeyError, IndexError):
            return db.set_pub(item["id"], acc, "unknown", error="Postiz accepted it but returned no post id.")
        return db.set_pub(item["id"], acc, "sent", post_id=pid)
    if r.status_code >= 500:
        return db.set_pub(item["id"], acc, "unknown", error=f"Postiz error {r.status_code}. Check the account before retrying.")
    db.set_pub(item["id"], acc, "failed", error=f"{r.status_code}: {r.text[:200]}")


def settle(db, item_id) -> str:
    """Work out the item's status from its accounts. 'sent' means Postiz has it but the network has not confirmed."""
    st = [p["status"] for p in db.pubs(item_id)]
    if "sent" in st or "sending" in st:
        return "publishing"
    good = st.count("posted")
    to = "posted" if good == len(st) else "partial" if good or "unknown" in st else "failed"
    db.move(item_id, to, error=None if to == "posted" else "; ".join(f"{p['name']}: {p['error']}" for p in db.pubs(item_id) if p["error"])[:500])
    return to


async def confirm(db) -> list[int]:
    """Ask Postiz whether sent posts went live. Returns items that just finished."""
    waiting = db.by_status("publishing")
    sent = [(i, p) for i in waiting for p in db.pubs(i["id"]) if p["status"] == "sent"]
    if not sent:
        return []
    now = datetime.now(timezone.utc)
    async with client() as c:
        r = await c.get("/posts", params={"startDate": (now - timedelta(days=2)).isoformat(), "endDate": (now + timedelta(days=1)).isoformat()})
        r.raise_for_status()
        state = {p["id"]: p for p in r.json()["posts"]}
    for item, p in sent:
        s, acc = state.get(p["post_id"], {}), {"id": p["integration_id"], "identifier": p["platform"], "name": p["name"]}
        age = now - datetime.fromisoformat(p["updated_at"])
        if s.get("state") == "PUBLISHED":
            db.set_pub(item["id"], acc, "posted", url=s.get("releaseURL"))
        elif s.get("state") == "ERROR":
            db.set_pub(item["id"], acc, "failed", error="The network rejected it; the reason is in Postiz.")
        elif age > timedelta(minutes=45):
            db.set_pub(item["id"], acc, "unknown", error="Postiz has not confirmed it after 45 minutes. Check the account.")
    return [i["id"] for i in {i["id"]: i for i, _ in sent}.values() if settle(db, i["id"]) != "publishing"]


def recover(db):
    """After a restart: anything caught mid-send is marked unknown rather than sent twice."""
    for item in db.by_status("publishing"):
        pubs = db.pubs(item["id"])
        for p in pubs:
            if p["status"] == "sending":
                db.set_pub(item["id"], {"id": p["integration_id"]}, "unknown", error="The bot stopped while sending. Check the account before retrying.")
        if pubs:
            settle(db, item["id"])
        else:
            db.move(item["id"], "approved")     # stopped before anything was sent
