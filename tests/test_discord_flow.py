"""Drives the bot's real handlers with stand-ins for Discord and for the generator."""
import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

import pytest

from gradmate_bot import bot, pipeline, publisher
from gradmate_bot.db import DB


class Chan:
    def __init__(self, cid, parent=None):
        self.id, self.parent_id, self.sent, self.edits, self.threads = cid, parent, [], [], []
        self.guild = NS(id=1, filesize_limit=10_000_000)

    async def send(self, content=None, **kw):
        kw["files"] = [f.fp.read() for f in kw.get("files") or []]
        self.sent.append({"content": content, **kw})
        return NS(id=len(self.sent))

    def get_partial_message(self, mid):
        async def edit(**kw):
            self.edits.append((mid, kw))
        return NS(edit=edit)

    async def create_thread(self, name, **_):
        t = Chan(100 + len(self.threads), self.id)
        self.threads.append(t)
        return t


class Click:
    def __init__(self, channel, uid=7):
        self.guild_id = 1
        self.channel, self.user, self.said, self.view, self._done = channel, NS(id=uid, roles=[]), [], None, False
        self.response = NS(is_done=lambda: self._done, defer=self._defer, edit_message=self._edit, send_message=self._say, send_modal=self._modal)
        self.followup = NS(send=self._say)

    async def _defer(self, **_): self._done = True
    async def _edit(self, **kw): self._done, self.view = True, kw.get("view")
    async def _say(self, text=None, **kw): self.said.append(text)
    async def _modal(self, m): self.modal = m


@pytest.fixture
def studio(tmp_path, monkeypatch):
    monkeypatch.setenv("DISCORD_APPROVERS", "7")
    monkeypatch.setenv("POSTIZ_API_KEY", "")
    monkeypatch.setattr(bot, "DB", lambda: DB(tmp_path / "t.db"))
    monkeypatch.setattr(pipeline, "MEDIA", tmp_path / "media")
    made = []

    async def make(db, item_id, progress=None):
        item = db.get(item_id)
        made.append(item["data"])
        if item["data"].get("note") == "explode":
            db.move(item_id, "failed", error="boom")
            raise RuntimeError("boom")
        f = pipeline.folder(item) / "slide1.png"
        f.write_bytes(b"png%d" % item_id)
        db.update(item_id, title=f"T{item_id}", caption="C", data=item["data"] | {"script": {"title": "T", "caption": "C", "background": "b"}})
        db.move(item_id, "review", media=[str(f)])
        return db.get(item_id)
    monkeypatch.setattr(pipeline, "make", make)

    def start():
        s = bot.Studio()
        s.channel, s.started, s.made = Chan(5), True, made
        s.get_channel = lambda cid: next((t for t in s.channel.threads if t.id == cid), None)
        return s
    return start


def actions(view):
    return [c.action for c in view.children] if view else []


def test_make_change_go_back_and_approve(studio):
    async def go():
        s = studio()
        item = await s.new_post("tip", "image")
        await s.worker()
        th = s.channel.threads[0]
        assert th.sent[-1]["files"] == [b"png1"] and actions(th.sent[-1]["view"]) == ["approve", "change", "skip"]

        c = Click(th)
        await s.act(c, "change", 1)
        assert "ask" in actions(c.view) and "main" in actions(c.view)
        await s.act(Click(th), "topic", 1)
        await s.worker()
        assert s.db.get(1)["status"] == "replaced" and s.db.get(2)["status"] == "review" and th.sent[-1]["files"] == [b"png2"]

        await s.revise(Click(th), s.db.get(2), "words", "explode")      # a change that fails can be undone
        await s.worker()
        assert "previous" in actions(th.sent[-1]["view"])
        await s.act(Click(th), "previous", 3)
        assert s.db.get(2)["status"] == "review" and s.db.get(3)["status"] == "rejected"

        await s.act(Click(th), "slot", 2)
        got = s.db.get(2)
        assert got["status"] == "approved" and got["scheduled_for"] > datetime.now(timezone.utc).isoformat()
        c = Click(th)
        await s.act(c, "change", 2)                                      # stale button: approved drafts cannot be changed
        assert actions(c.view) == ["approve", "unapprove"]
        return item
    asyncio.run(go())


def test_only_approvers_and_only_in_the_studio(studio):
    async def go():
        s = studio()
        await s.new_post("tip", "image")
        await s.worker()
        c = Click(s.channel.threads[0], uid=8)
        await s.act(c, "now", 1)
        assert "approvers" in c.said[0] and s.db.get(1)["status"] == "review"
        c = Click(Chan(999))
        await s.act(c, "now", 1)
        assert s.db.get(1)["status"] == "review"
    asyncio.run(go())


def test_autopilot_never_covers_protected_kinds(studio):
    async def go():
        s = studio()
        s.db.set_setting("autopilot", ["tip", "immigration"])
        assert s.autopilot() == ["tip"]
        await s.new_post("tip", "image", auto=True)
        await s.new_post("immigration", "image", auto=True)
        await s.new_post("tip", "image")
        for _ in range(3):
            await s.worker()
        assert [s.db.get(i)["status"] for i in (1, 2, 3)] == ["approved", "review", "review"]
    asyncio.run(go())


def test_late_posts_ask_again_and_due_posts_go_once(studio, monkeypatch):
    async def go():
        s, sent = studio(), []
        monkeypatch.setattr(publisher, "configured", lambda: True)

        async def confirm(db): return []

        async def publish(db, item):
            sent.append(item["id"])
            db.move(item["id"], "posted")
            return db.get(item["id"])

        async def no_sleep(_): pass
        monkeypatch.setattr(publisher, "confirm", confirm)
        monkeypatch.setattr(publisher, "publish", publish)
        monkeypatch.setattr(bot.asyncio, "sleep", no_sleep)
        for hours in (30, 1, -1):
            i = await s.new_post("tip", "image")
            await s.worker()
            s.db.move(i["id"], "approved", scheduled_for=(datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat(timespec="seconds"))
        s.db.set_setting("paused", True)
        await s.outbox()
        assert sent == []
        s.db.set_setting("paused", False)
        await s.outbox()
        await s.outbox()
        assert sent == [2] and [s.db.get(i)["status"] for i in (1, 2, 3)] == ["review", "posted", "approved"]
    asyncio.run(go())


def test_report_and_home_render(studio):
    async def go():
        s = studio()
        await s.new_post("tip", "image")
        await s.worker()
        await s.report(datetime.now(bot.TZ))
        e = s.channel.sent[-1]["embed"]
        assert "T1" in e.fields[1].value and any("Postiz is not connected" in f.value for f in e.fields)
        for a in ("create", "queue", "calendar", "clips", "settings"):
            c = Click(s.channel)
            await s.act(c, a, 0)
        for k in bot.content.KINDS:
            s.create_options(k)
    asyncio.run(go())
