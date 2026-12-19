"""The Discord studio: a home panel, one thread per draft, and buttons that open one small step at a time."""
import asyncio
import io
import logging
import re
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import discord
from discord import ui

from . import comfy, content, pipeline, publisher, sources, video
from .config import CFG, CLIPS, TZ, env
from .db import DB
from .llm import ask_json, obj

log = logging.getLogger("bot")
ORANGE, GREEN, GREY, RED = 0xF2811E, 0x12805C, 0x5F594B, 0xC0392B
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
B = discord.ButtonStyle
STATUS = {"making": "🛠️ Being made", "review": "👀 Waiting for you", "approved": "✅ Approved", "publishing": "📤 Publishing", "posted": "🎉 Posted",
          "partial": "⚠️ Partly posted", "failed": "❌ Failed", "rejected": "🗑️ Skipped", "replaced": "🔁 Replaced by a newer version"}


def label(kind):
    return f"{content.KINDS[kind][0]} {content.KINDS[kind][1]}"


def stamp(iso, style="f"):
    return f"<t:{int(datetime.fromisoformat(iso).timestamp())}:{style}>"


def is_approver(user) -> bool:
    ids = {int(x) for x in re.findall(r"\d+", env("DISCORD_APPROVERS"))}
    if ids:
        return user.id in ids or any(r.id in ids for r in getattr(user, "roles", []))
    return getattr(getattr(user, "guild_permissions", None), "manage_guild", False)


def next_slots(db, n=1, after=None) -> list[datetime]:
    """The next free posting times; a slot holds one approved post."""
    taken = {datetime.fromisoformat(i["scheduled_for"]) for i in db.by_status("approved") if i["scheduled_for"]}
    t, out = after or datetime.now(TZ), []
    for d in range(60):
        for s in sorted(CFG["posting_slots"]):
            h, m = map(int, s.split(":"))
            at = (t + timedelta(days=d)).replace(hour=h, minute=m, second=0, microsecond=0)
            if at > t + timedelta(minutes=2) and at.astimezone(timezone.utc) not in taken:
                out.append(at)
                if len(out) == n:
                    return out
    return out


def parse_when(text, now=None) -> datetime:
    """'18:30', 'tomorrow 9:00', 'fri 20:15' or '2026-12-24 18:30', in the studio's timezone."""
    now = now or datetime.now(TZ)
    t = text.strip().lower()
    m = re.search(r"(\d{1,2}):(\d{2})\s*(am|pm)?$", t)
    if not m:
        raise ValueError("I need a time such as 18:30 or fri 20:15.")
    h, mi = int(m[1]), int(m[2])
    if m[3]:
        if not 1 <= h <= 12:
            raise ValueError("That time does not exist.")
        h = h % 12 + (12 if m[3] == "pm" else 0)
    if h > 23 or mi > 59:
        raise ValueError("That time does not exist.")
    day = t[: m.start()].strip()
    at = now.replace(hour=h, minute=mi, second=0, microsecond=0)
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        y, mo, dd = map(int, day.split("-"))
        at = at.replace(year=y, month=mo, day=dd)
    elif day == "tomorrow":
        at += timedelta(days=1)
    elif day[:3] in DAYS:
        at += timedelta(days=(DAYS.index(day[:3]) - now.weekday()) % 7)
        if at <= now:
            at += timedelta(days=7)
    elif day in ("", "today"):
        if at <= now and not day:
            at += timedelta(days=1)
    else:
        raise ValueError("I did not understand the day. Try: tomorrow 9:00, fri 20:15 or 2026-12-24 18:30.")
    if at <= now:
        raise ValueError("That time has already passed.")
    return at


# --- draft messages --------------------------------------------------------------------
def draft_embed(db, item):
    color = {"review": ORANGE, "approved": GREEN, "posted": GREEN, "failed": RED, "partial": RED}.get(item["status"], GREY)
    e = discord.Embed(title=(item["title"] or label(item["kind"]))[:250], description=(item["caption"] or "")[:3500], color=color)
    v = [i["id"] for i in db.versions(item["root_id"])]
    status = STATUS[item["status"]]
    if item["status"] == "approved" and item["scheduled_for"]:
        status += f", goes out {stamp(item['scheduled_for'])} ({stamp(item['scheduled_for'], 'R')})"
    e.add_field(name="Status", value=status, inline=False)
    if item["error"]:
        e.add_field(name="What happened", value=item["error"][:1000], inline=False)
    pubs = db.pubs(item["id"])
    if pubs:
        icon = {"posted": "✅", "sent": "⏳", "sending": "⏳", "failed": "❌", "unknown": "❓"}
        e.add_field(name="Accounts", value="\n".join(f"{icon[p['status']]} {p['name']} ({p['platform']})" + (f" [open]({p['url']})" if p["url"] else "") for p in pubs)[:1000], inline=False)
    e.set_footer(text=f"#{item['id']} · {label(item['kind'])} · {item['format']}" + (f" · version {v.index(item['id']) + 1} of {len(v)}" if len(v) > 1 else ""))
    return e


def btn(action, item_id, text, style=B.secondary, emoji=None, row=None):
    return Act(action, item_id, text, style, emoji, row)


def view_of(*buttons):
    v = ui.View(timeout=None)
    for b in buttons:
        v.add_item(b)
    return v


def draft_view(item, step="main"):
    """Each step shows only the choices that make sense there, with a way back."""
    i, s, k = item["id"], item["status"], item["kind"]
    back = btn("main", i, "Back", emoji="↩️", row=4)
    if step == "approve":
        return view_of(btn("slot", i, "Next free slot", B.success, "📅"), btn("when", i, "Pick a time", emoji="🕒"), btn("now", i, "Post right now", emoji="🚀"),
                       btn("accounts", i, "Choose accounts", emoji="👥", row=1), back)
    if step == "change":
        b = [btn("words", i, "New wording", emoji="✍️")]
        script = (item["data"] or {}).get("script") or {}
        if script.get("scene") or script.get("background"):
            b.append(btn("look", i, "New picture", emoji="🎨"))
        if k not in ("custom", "clip"):
            b.append(btn("topic", i, "Different topic", emoji="🎲"))
        if k not in content.VIDEO_ONLY:
            b.append(btn("format", i, "Make it a video" if item["format"] == "image" else "Make it images", emoji="🎞️"))
        return view_of(*b, btn("ask", i, "Tell me what to change", B.primary, "💬", 1), btn("edit", i, "Edit the caption myself", emoji="⌨️", row=1),
                       btn("versions", i, "Earlier versions", emoji="🕘", row=1), back)
    if s == "review":
        return view_of(btn("approve", i, "Approve", B.success, "✅"), btn("change", i, "Change", B.primary, "✏️"), btn("skip", i, "Skip", emoji="🗑️"))
    if s == "approved":
        return view_of(btn("approve", i, "Change time or accounts", B.primary, "🕒"), btn("unapprove", i, "Back to review", emoji="↩️"))
    if s in ("failed", "partial"):
        made = bool(item["media"])
        b = [btn("retry", i, "Try failed accounts again" if made else "Try again", B.primary, "🔁")]
        if s == "failed":
            if item.get("parent_id") and not made:
                b.append(btn("previous", i, "Go back to the last version", emoji="↩️"))
            b.append(btn("skip", i, "Skip", emoji="🗑️"))
        return view_of(*b)
    if s == "rejected":
        return view_of(btn("restore", i, "Bring it back", emoji="↩️"))
    return None


class Act(ui.DynamicItem[ui.Button], template=r"gm:(?P<a>[a-z_]+):(?P<i>\d+)"):
    """Every persistent button. The action and the draft live in its id, so buttons keep working after a restart."""

    def __init__(self, action, item_id, text="…", style=B.secondary, emoji=None, row=None):
        super().__init__(ui.Button(label=text, style=style, emoji=emoji, row=row, custom_id=f"gm:{action}:{item_id}"))
        self.action, self.item_id = action, item_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["a"], int(match["i"]), item.label, item.style, item.emoji)

    async def callback(self, it: discord.Interaction):
        await it.client.act(it, self.action, self.item_id)


class Ask(ui.Modal):
    """One-question form."""

    def __init__(self, title, question, done, *, default="", placeholder="", long=True, limit=1000):
        super().__init__(title=title[:45])
        self.box = ui.TextInput(label=question[:45], default=default[:limit], placeholder=placeholder[:100], max_length=limit,
                                style=discord.TextStyle.paragraph if long else discord.TextStyle.short)
        self.add_item(self.box)
        self.done = done

    async def on_submit(self, it):
        await self.done(it, self.box.value.strip())


class EditPost(ui.Modal, title="Edit the post"):
    def __init__(self, item):
        super().__init__()
        self.item = item
        self.t = ui.TextInput(label="Title", default=item["title"][:200], max_length=200)
        self.c = ui.TextInput(label="Caption", default=item["caption"][:4000], max_length=4000, style=discord.TextStyle.paragraph)
        self.add_item(self.t)
        self.add_item(self.c)

    async def on_submit(self, it):
        db, item = it.client.db, it.client.db.get(self.item["id"])
        if item["status"] != "review":
            return await it.response.send_message("This draft is no longer in review.", ephemeral=True)
        db.update(item["id"], title=self.t.value.strip(), caption=self.c.value.strip())
        await it.response.defer()
        await it.client.refresh(item["id"])


class Pick(ui.Select):
    def __init__(self, options, done, placeholder, **kw):
        super().__init__(options=options[:25], placeholder=placeholder, **kw)
        self.done = done

    async def callback(self, it):
        await self.done(it, self.values)


# --- the bot ------------------------------------------------------------------------------
class Studio(discord.Client):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(intents=intents, allowed_mentions=discord.AllowedMentions.none())
        self.db = DB()
        self.tree = discord.app_commands.CommandTree(self)
        self.jobs: asyncio.Queue = asyncio.Queue()
        self.tasks, self.started = [], False

    async def setup_hook(self):
        self.add_dynamic_items(Act)

        @self.tree.command(name="studio", description="Open the GradMate content studio")
        async def studio(it: discord.Interaction):
            if not self.in_studio(it.channel):
                return await it.response.send_message("Use this in the studio channel.", ephemeral=True)
            await it.response.send_message(embed=self.home_embed(), view=self.home_view())

    async def on_ready(self):
        log.info("Signed in as %s", self.user)
        if self.started:
            return
        self.started = True
        self.channel = self.get_channel(int(env("DISCORD_CHANNEL_ID"))) or await self.fetch_channel(int(env("DISCORD_CHANNEL_ID")))
        self.tree.copy_global_to(guild=self.channel.guild)
        await self.tree.sync(guild=self.channel.guild)
        publisher.recover(self.db)
        for item in self.db.by_status("making"):      # interrupted by a restart
            await self.jobs.put(item["id"])
        for loop in (self.worker, self.clock, self.outbox):
            self.tasks.append(asyncio.create_task(self.forever(loop), name=loop.__name__))
        if self.db.claim_run("welcome"):
            msg = await self.channel.send(embed=self.home_embed(), view=self.home_view())
            try:
                await msg.pin()
            except discord.HTTPException:
                pass

    async def forever(self, step):
        while True:
            try:
                await step()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("%s failed; continuing", step.__name__)
                await asyncio.sleep(20)

    def in_studio(self, ch):
        return bool(ch) and (ch.id == self.channel.id or getattr(ch, "parent_id", None) == self.channel.id)

    # home ------------------------------------------------------------------------------------
    def home_embed(self):
        n = len(self.db.by_status("review"))
        up = self.db.by_status("approved")
        e = discord.Embed(title="GradMate Studio", color=ORANGE,
                          description="Make a post, review what is waiting, or just type what you want in this channel.\nDrop a video here and I'll turn it into a post.")
        e.add_field(name="Waiting for you", value=f"{n} draft{'s' * (n != 1)}")
        nxt = min((i["scheduled_for"] for i in up if i["scheduled_for"]), default=None)
        e.add_field(name="Next post", value=stamp(nxt, "R") if nxt else "Nothing scheduled")
        return e

    def home_view(self):
        return view_of(btn("create", 0, "Create a post", B.success, "✨"), btn("queue", 0, "Review drafts", B.primary, "👀"),
                       btn("calendar", 0, "Calendar", emoji="📅"), btn("clips", 0, "My clips", emoji="🎬"), btn("settings", 0, "Settings", emoji="⚙️"))

    # routing -----------------------------------------------------------------------------------
    async def act(self, it, action, item_id):
        if not self.in_studio(it.channel):
            return await it.response.send_message("Use this in the studio channel.", ephemeral=True)
        if not is_approver(it.user):
            return await it.response.send_message("Only approvers can use the studio buttons. Ask an admin to add you to DISCORD_APPROVERS.", ephemeral=True)
        if item_id == 0:
            return await getattr(self, f"home_{action}")(it)
        item = self.db.get(item_id)
        if not item:
            return await it.response.send_message("That draft no longer exists.", ephemeral=True)
        await getattr(self, f"do_{action}")(it, item)

    async def step(self, it, item, step):
        item = self.db.get(item["id"])
        ok = {"approve": ("review", "approved"), "change": ("review",)}.get(step)
        if ok and item["status"] not in ok:
            step = "main"
        await it.response.edit_message(embed=draft_embed(self.db, item), view=draft_view(item, step))

    async def do_main(self, it, item): await self.step(it, item, "main")
    async def do_approve(self, it, item): await self.step(it, item, "approve")
    async def do_change(self, it, item): await self.step(it, item, "change")

    # approving
    async def schedule(self, it, item, at: datetime):
        iso = at.astimezone(timezone.utc).isoformat(timespec="seconds")
        ok = self.db.move(item["id"], "approved", frm="review", scheduled_for=iso, approved_by=str(it.user), error=None)
        if not ok and self.db.get(item["id"])["status"] == "approved":
            self.db.update(item["id"], scheduled_for=iso)
            ok = True
        if not it.response.is_done():
            await it.response.defer()
        if not ok:
            await it.followup.send("This draft changed in the meantime, so nothing was scheduled.", ephemeral=True)
        elif not publisher.configured():
            await it.followup.send("Approved. Publishing is not connected yet, so it will wait here until Postiz is set up.", ephemeral=True)
        await self.refresh(item["id"])

    async def do_slot(self, it, item): await self.schedule(it, item, next_slots(self.db)[0])
    async def do_now(self, it, item): await self.schedule(it, item, datetime.now(TZ))

    async def do_when(self, it, item):
        async def done(it2, text):
            try:
                at = parse_when(text)
            except ValueError as e:
                return await it2.response.send_message(str(e), ephemeral=True)
            await self.schedule(it2, item, at)
        await it.response.send_modal(Ask("When should it go out?", f"Time ({CFG['timezone']})"[:45], done, long=False, limit=40, placeholder="18:30, tomorrow 9:00, fri 20:15"))

    async def do_accounts(self, it, item):
        await it.response.defer(ephemeral=True, thinking=True)
        try:
            accs = [a for a in await publisher.accounts() if publisher.suits(item, a)]
        except Exception as e:
            return await it.followup.send(f"I could not read your accounts: {e}", ephemeral=True)
        if not accs:
            return await it.followup.send("No connected account accepts this kind of post.", ephemeral=True)
        opts = [discord.SelectOption(label=f"{a['name']} ({a['identifier']})"[:100], value=a["id"], default=item["targets"] is None or a["id"] in item["targets"]) for a in accs]

        async def done(it2, values):
            if self.db.get(item["id"])["status"] not in ("review", "approved"):
                return await it2.response.edit_message(content="This post is already on its way.", view=None)
            self.db.update(item["id"], targets=values)
            await it2.response.edit_message(content=f"Saved. It will go to {len(values)} account{'s' * (len(values) != 1)}. Now pick when.", view=None)
        v = ui.View(timeout=600)
        v.add_item(Pick(opts, done, "Where should it go?", min_values=1, max_values=len(opts[:25])))
        await it.followup.send("Choose the accounts for this post:", view=v, ephemeral=True)

    async def do_unapprove(self, it, item):
        ok = self.db.move(item["id"], "review", frm="approved", scheduled_for=None)
        await it.response.defer()
        if not ok:
            await it.followup.send("Too late, it is already being published.", ephemeral=True)
        await self.refresh(item["id"])

    async def do_skip(self, it, item):
        self.db.move(item["id"], "rejected")
        await self.step(it, item, "main")

    async def do_restore(self, it, item):
        self.db.move(item["id"], "review" if item["media"] else "rejected", frm="rejected")
        await self.step(it, item, "main")

    async def do_retry(self, it, item):
        await it.response.defer()
        if item["media"]:
            if self.db.move(item["id"], "publishing", frm=("failed", "partial"), error=None):
                await self.refresh(item["id"])
                asyncio.create_task(self.send_out(item["id"]))
        else:
            if self.db.move(item["id"], "rejected", frm="failed"):
                new = self.db.create(item["kind"], item["format"], parent=item, data=item["data"], source_key=item["source_key"])
                await self.start_version(it, item, new)

    async def do_previous(self, it, item):
        """After a change that failed: bring back the newest version that has files."""
        await it.response.defer()
        old = next((v for v in reversed(self.db.versions(item["root_id"])) if v["media"] and v["status"] == "replaced"), None)
        if old and self.db.move(item["id"], "rejected", frm="failed") and self.db.move(old["id"], "review"):
            await self.refresh(item["id"])
            await self.show_draft(self.db.get(old["id"]))
        else:
            await it.followup.send("There is no earlier version to go back to.", ephemeral=True)

    # changing
    async def revise(self, it, item, mode, note=None):
        if not it.response.is_done():
            await it.response.defer()
        try:
            new = pipeline.branch(self.db, item, mode, note)
        except ValueError as e:
            return await it.followup.send(str(e), ephemeral=True)
        if not self.db.move(item["id"], "replaced", frm="review"):
            self.db.move(new["id"], "failed", error="The draft changed in the meantime.")
            return await it.followup.send("This draft is no longer in review.", ephemeral=True)
        await self.start_version(it, item, new)

    async def start_version(self, it, old, new):
        self.db.update(new["id"], thread_id=old["thread_id"])
        await self.refresh(old["id"])
        await self.enqueue(new["id"])

    async def do_words(self, it, item): await self.revise(it, item, "words", "Write a fresh take with a different angle.")
    async def do_look(self, it, item): await self.revise(it, item, "look")
    async def do_topic(self, it, item): await self.revise(it, item, "topic")
    async def do_format(self, it, item): await self.revise(it, item, "format")

    async def do_ask(self, it, item):
        async def done(it2, text):
            await it2.response.defer()
            await self.change_by_text(it2, item, text)
        await it.response.send_modal(Ask("What should I change?", "Your note", done, placeholder="Make it funnier and mention IELTS"))

    async def change_by_text(self, it, item, text):
        script = item["data"].get("script") or {}
        mode = "words"
        if script.get("scene") or script.get("background"):
            r = await ask_json(f"A teammate reviewed a social post and said:\n{text}\n\nShould we change only the picture/video visuals, only the words, or both (a new scene, character or story changes both)?",
                               obj(part={"type": "string", "enum": ["visuals", "words", "both"]}), system="You classify requests.", temperature=0)
            mode = {"visuals": "look", "words": "words", "both": "all"}[r["part"]]
        await self.revise(it, item, mode, text)

    async def do_edit(self, it, item):
        await it.response.send_modal(EditPost(item))

    async def do_versions(self, it, item):
        vs = [v for v in self.db.versions(item["root_id"]) if v["media"] and v["id"] != item["id"]]
        if not vs:
            return await it.response.send_message("This is the only version so far.", ephemeral=True)

        async def done(it2, values):
            old, cur = self.db.get(int(values[0])), self.db.get(item["id"])
            if cur["status"] != "review" or old["status"] not in ("replaced", "rejected"):
                return await it2.response.edit_message(content="These versions changed in the meantime.", view=None)
            self.db.move(cur["id"], "replaced")
            self.db.move(old["id"], "review")
            await it2.response.edit_message(content="Switched. The chosen version is below.", view=None)
            await self.refresh(cur["id"])
            await self.show_draft(self.db.get(old["id"]))
        v = ui.View(timeout=600)
        v.add_item(Pick([discord.SelectOption(label=f"#{x['id']} {x['title']}"[:100], value=str(x["id"]), description=f"{x['format']}, {x['created_at'][:16]}") for x in vs[-25:]], done, "Go back to…"))
        await it.response.send_message("Which version should be the current one?", view=v, ephemeral=True)

    # home steps ---------------------------------------------------------------------------------
    async def home_create(self, it):
        await it.response.send_message(**self.create_kind(), ephemeral=True)

    def create_kind(self):
        async def done(it2, values):
            await it2.response.edit_message(**self.create_options(values[0]))
        v = ui.View(timeout=600)
        v.add_item(Pick([discord.SelectOption(label=n, value=k, emoji=e, description=d[:100]) for k, (e, n, d) in content.KINDS.items() if k != "clip"], done, "What kind of post?"))
        return {"content": "**Step 1 of 2.** What are we making?", "view": v}

    def create_options(self, kind):
        v = ui.View(timeout=600)

        def add(text, fmt, style=B.primary, emoji=None, choice=None, ask=None):
            b = ui.Button(label=text, style=style, emoji=emoji)

            async def cb(it):
                if ask:
                    async def done(it2, value):
                        if kind == "vocabulary" and not re.fullmatch(r"[A-Za-z][A-Za-z-]{2,24}", value):
                            return await it2.response.send_message("Give me a single English word.", ephemeral=True)
                        await it2.response.edit_message(content="On it. The draft will appear in its own thread.", view=None)
                        await self.new_post(kind, fmt, value)
                    return await it.response.send_modal(Ask(content.KINDS[kind][1], ask, done, long=kind != "vocabulary", limit=800 if kind != "vocabulary" else 25))
                await it.response.edit_message(content="On it. The draft will appear in its own thread.", view=None)
                await self.new_post(kind, fmt, choice)
            b.callback = cb
            v.add_item(b)
        if kind == "custom":
            add("Images", "image", emoji="🖼️", ask="Describe your idea")
            add("Video", "video", emoji="🎞️", ask="Describe your idea")
        else:
            first = pipeline.default_format(kind)
            for fmt in (first,) if kind in content.VIDEO_ONLY else (first, "image" if first == "video" else "video"):
                add("Video" if fmt == "video" else "Images", fmt, B.success if fmt == first else B.primary, "🎞️" if fmt == "video" else "🖼️")
            if kind == "vocabulary":
                add("Choose the word", "video", B.secondary, "🔤", ask="Which word?")
            if kind == "assistantship":
                add("Search the web instead", "image", B.secondary, "🌐", choice="web")
        back = ui.Button(label="Back", emoji="↩️", row=1)

        async def go_back(it):
            await it.response.edit_message(**self.create_kind())
        back.callback = go_back
        v.add_item(back)
        return {"content": f"**Step 2 of 2.** {label(kind)}: {content.KINDS[kind][2]}.", "view": v}

    async def home_queue(self, it):
        items = self.db.by_status("review", "failed", "partial")[-20:]
        if not items:
            return await it.response.send_message("Nothing is waiting. 🎉", ephemeral=True)
        g = it.guild_id
        lines = [f"{STATUS[i['status']].split()[0]} [{(i['title'] or label(i['kind']))[:80]}](https://discord.com/channels/{g}/{i['thread_id'] or self.channel.id})" for i in items]
        await it.response.send_message(embed=discord.Embed(title="Waiting for you", description="\n".join(lines)[:4000], color=ORANGE), ephemeral=True)

    async def home_calendar(self, it):
        e = discord.Embed(title="Calendar", color=GREEN)
        up = sorted((i for i in self.db.by_status("approved") if i["scheduled_for"]), key=lambda i: i["scheduled_for"])
        e.add_field(name="Going out", value="\n".join(f"{stamp(i['scheduled_for'])} {i['title'][:60]}" for i in up[:12])[:1000] or "Nothing approved yet", inline=False)
        s = CFG["schedule"]
        e.add_field(name="Made every day", value="\n".join(f"{x['at']} {label(x['kind'])} ({x['format']})" for x in s["daily"]) or "Nothing", inline=False)
        e.add_field(name="Made every week", value="\n".join(f"{x['day'].title()} {x['at']} {label(x['kind'])} ({x['format']})" for x in s["weekly"]) or "Nothing", inline=False)
        e.set_footer(text=f"Times are {CFG['timezone']}. Edit config.yaml to change them.")
        await it.response.send_message(embed=e, ephemeral=True)

    async def home_clips(self, it):
        clips = self.db.q("SELECT * FROM clips WHERE used=0 ORDER BY id DESC LIMIT 25")
        if not clips:
            return await it.response.send_message("No unused clips. Drop a video in this channel, with a line about what it shows.", ephemeral=True)

        async def done(it2, values):
            await it2.response.edit_message(content="On it. The draft will appear in its own thread.", view=None)
            await self.use_clip(int(values[0]))
        v = ui.View(timeout=600)
        v.add_item(Pick([discord.SelectOption(label=(c["note"] or Path(c["path"]).name)[:100], value=str(c["id"]), description=f"from {c['author']}, {c['created_at'][:10]}"[:100]) for c in clips], done, "Pick a clip"))
        await it.response.send_message("Which clip should become a post?", view=v, ephemeral=True)

    def autopilot(self):
        return [k for k in self.db.setting("autopilot", CFG["autopilot"]) if k not in CFG["never_autopilot"]]

    async def home_settings(self, it):
        on = self.autopilot()
        paused = self.db.setting("paused", False)

        async def done(it2, values):
            self.db.set_setting("autopilot", [v for v in values if v != "none"])
            names = ", ".join(label(v) for v in values if v != "none")
            await it2.response.edit_message(content=f"Autopilot: {names or 'off, everything waits for approval'}.", view=None)

        async def toggle(it2):
            self.db.set_setting("paused", not paused)
            await it2.response.edit_message(content="Publishing is running again." if paused else "Publishing is paused. Drafts are still made.", view=None)
        opts = [discord.SelectOption(label="Nothing, I approve everything", value="none", default=not on)]
        opts += [discord.SelectOption(label=n, value=k, emoji=e, default=k in on) for k, (e, n, _) in content.KINDS.items() if k not in CFG["never_autopilot"] and k != "custom"]
        v = ui.View(timeout=600)
        v.add_item(Pick(opts, done, "Which kinds may post without approval?", min_values=1, max_values=len(opts)))
        b = ui.Button(label="Resume publishing" if paused else "Pause all publishing", emoji="▶️" if paused else "⏸️", style=B.success if paused else B.danger)
        b.callback = toggle
        v.add_item(b)
        await it.response.send_message("**Settings.** Autopilot publishes new scheduled drafts of these kinds at the next free slot, without asking.\n"
                                       f"Always needs approval: {', '.join(label(k) for k in CFG['never_autopilot'])}.", view=v, ephemeral=True)

    # making ----------------------------------------------------------------------------------------
    async def new_post(self, kind, fmt, choice=None, auto=False):
        item = self.db.create(kind, fmt, data={"choice": choice, "auto": auto})
        await self.enqueue(item["id"])
        return item

    async def use_clip(self, clip_id):
        clip = self.db.q("SELECT * FROM clips WHERE id=?", clip_id)[0]
        item = self.db.create("clip", "video", data={"topic": {"note": clip["note"]}}, source_key=str(clip_id))
        dst = pipeline.folder(item) / "source.mp4"
        dst.unlink(missing_ok=True)
        dst.hardlink_to(clip["path"])
        self.db.x("UPDATE clips SET used=1 WHERE id=?", clip_id)
        await self.enqueue(item["id"])

    async def thread_for(self, item):
        if item["thread_id"]:
            try:
                return self.get_channel(item["thread_id"]) or await self.fetch_channel(item["thread_id"])
            except discord.NotFound:
                pass
        t = await self.channel.create_thread(name=f"{label(item['kind'])} #{item['root_id']}"[:100], type=discord.ChannelType.public_thread, auto_archive_duration=4320)
        self.db.update(item["id"], thread_id=t.id)
        return t

    async def enqueue(self, item_id):
        item = self.db.get(item_id)
        thread = await self.thread_for(item)
        wait = self.jobs.qsize()
        msg = await thread.send(f"🛠️ {label(item['kind'])} is in the queue" + (f", {wait} ahead of it." if wait else "."))
        self.db.update(item_id, message_id=msg.id)
        await self.jobs.put(item_id)

    async def worker(self):
        item_id = await self.jobs.get()
        item = self.db.get(item_id)
        if not item or item["status"] != "making":
            return
        thread = await self.thread_for(item)
        msg = thread.get_partial_message(item["message_id"]) if item["message_id"] else None

        async def progress(text):
            if msg:
                try:
                    await msg.edit(content=f"🛠️ {text}…")
                except discord.HTTPException:
                    pass
        try:
            item = await pipeline.make(self.db, item_id, progress=progress)
        except sources.NothingToPost as e:
            self.db.move(item_id, "rejected", frm="failed")
            return await thread.send(f"ℹ️ {e}")
        except Exception as e:
            log.exception("making #%s failed", item_id)
            item = self.db.get(item_id)
            m = await thread.send(embed=draft_embed(self.db, item), view=draft_view(item))
            self.db.update(item_id, message_id=m.id)
            if item["data"].get("auto"):
                await self.channel.send(f"❌ The scheduled {label(item['kind'])} could not be made: {str(e)[:200]} See <#{thread.id}>.")
            return
        if msg:
            await msg.edit(content="🛠️ Done.")
        auto = item["data"].get("auto") and item["kind"] in self.autopilot() and not item["parent_id"]
        if auto:
            self.db.move(item_id, "approved", scheduled_for=next_slots(self.db)[0].astimezone(timezone.utc).isoformat(timespec="seconds"), approved_by="autopilot")
        await self.show_draft(self.db.get(item_id))
        if not item["parent_id"]:
            await self.channel.send(f"{'🤖 Autopilot scheduled' if auto else '👀 Ready for review'}: **{item['title'][:120]}** in <#{thread.id}>")

    async def show_draft(self, item):
        """Post the draft with its files attached, so it can be downloaded from the chat."""
        thread = await self.thread_for(item)
        limit = thread.guild.filesize_limit - 200_000
        with tempfile.TemporaryDirectory() as tmp:
            files, note = [], None
            for n, m in enumerate(item["media"]):
                p = Path(m)
                try:
                    small = await asyncio.to_thread(video.fit_size, p, limit, Path(tmp) / p.name) if p.suffix == ".mp4" else p
                except ValueError as e:
                    note = f"The video is {e}. Full file on the server: `{p}`"
                    continue
                if small != p:
                    note = f"This is a smaller copy for Discord. The full-quality file that gets published is on the server: `{p}`"
                files.append(discord.File(small, filename=f"gradmate-{item['id']}-{n + 1}{p.suffix}"))
            total = sum(Path(f.fp.name).stat().st_size for f in files)
            if total > limit and len(files) > 1:          # several slides can exceed the limit together
                for f in files[:-1]:
                    await thread.send(file=f)
                files = files[-1:]
            msg = await thread.send(content=note, embed=draft_embed(self.db, item), files=files, view=draft_view(item) or discord.utils.MISSING)
        self.db.update(item["id"], message_id=msg.id)

    async def refresh(self, item_id):
        item = self.db.get(item_id)
        if not item["message_id"] or not item["thread_id"]:
            return
        try:
            thread = await self.thread_for(item)
            await thread.get_partial_message(item["message_id"]).edit(embed=draft_embed(self.db, item), view=draft_view(item))
        except discord.HTTPException:
            log.warning("could not refresh #%s", item_id)

    # publishing ----------------------------------------------------------------------------------------
    async def send_out(self, item_id):
        item = await publisher.publish(self.db, self.db.get(item_id))
        await self.refresh(item_id)
        if item["status"] != "publishing":
            await self.announce(item)

    async def announce(self, item):
        await self.refresh(item["id"])
        ch = await self.thread_for(item)
        if item["status"] == "posted":
            await ch.send("🎉 Live on " + ", ".join(p["url"] or p["name"] for p in self.db.pubs(item["id"])))
        else:
            await self.channel.send(f"{STATUS[item['status']]}: **{item['title'][:100]}** {(item['error'] or '')[:300]} See <#{ch.id}>.")

    async def outbox(self):
        if publisher.configured():
            if not self.db.setting("paused", False):
                now = datetime.now(timezone.utc).isoformat(timespec="seconds")
                late = (datetime.now(timezone.utc) - timedelta(hours=6)).isoformat(timespec="seconds")
                for item in self.db.by_status("approved"):
                    if not item["scheduled_for"] or item["scheduled_for"] > now:
                        continue
                    if item["scheduled_for"] < late:       # missed while offline or paused: ask again instead of posting a burst
                        if self.db.move(item["id"], "review", frm="approved", scheduled_for=None, error="It missed its posting time, so it needs a new one."):
                            await self.refresh(item["id"])
                            await self.channel.send(f"⏰ **{item['title'][:100]}** missed its posting time. Please approve it again in <#{item['thread_id']}>.")
                    elif self.db.move(item["id"], "publishing", frm="approved"):
                        await self.send_out(item["id"])
            for item_id in await publisher.confirm(self.db):
                await self.announce(self.db.get(item_id))
        await asyncio.sleep(30)

    # clock ------------------------------------------------------------------------------------------------
    async def clock(self):
        now = datetime.now(TZ)
        for slot in due(now, CFG["schedule"]):
            if self.db.claim_run(slot["key"]):
                choice = "web" if slot["kind"] == "assistantship" and CFG["web_search"]["enabled"] and now.toordinal() % 2 else None
                await self.new_post(slot["kind"], slot["format"], choice, auto=True)
        if passed(now, CFG["report_at"]) and self.db.claim_run(f"report:{now.date()}"):
            await self.report(now)
        c = CFG["clip_request"]
        if c and DAYS[now.weekday()] == c["day"] and passed(now, c["at"]) and self.db.claim_run(f"clips:{now.date()}"):
            await self.channel.send(embed=discord.Embed(title="🎬 Got any clips this week?", color=ORANGE, description=(
                "Drop a short video here with one line about it. I'll add captions, branding and a post.\n\nIdeas: a team member's best application tip, a mentor answering one "
                "question, a screen recording of Atlas at work, or a student's reaction to an offer (with their permission).")))
        await asyncio.sleep(30)

    async def report(self, now):
        since = (now - timedelta(days=1)).astimezone(timezone.utc).isoformat()
        posted = [i for i in self.db.by_status("posted", "partial") if i["updated_at"] >= since]
        wait = self.db.by_status("review")
        up = sorted((i for i in self.db.by_status("approved") if i["scheduled_for"]), key=lambda i: i["scheduled_for"])
        e = discord.Embed(title=f"Good morning! {now:%A}, {now.day} {now:%B}", color=ORANGE)
        line = lambda i: f"• [{i['title'][:70]}](https://discord.com/channels/{self.channel.guild.id}/{i['thread_id']})"
        e.add_field(name="Posted since yesterday", value="\n".join(map(line, posted[:8]))[:1000] or "Nothing", inline=False)
        e.add_field(name="Waiting for your approval", value="\n".join(map(line, wait[-8:]))[:1000] or "Nothing", inline=False)
        e.add_field(name="Going out next", value="\n".join(f"{stamp(i['scheduled_for'], 'R')} {i['title'][:60]}" for i in up[:5])[:1000] or "Nothing approved", inline=False)
        warn = [f"{len(self.db.by_status('failed'))} failed drafts need a look"] if self.db.by_status("failed") else []
        if not publisher.configured():
            warn.append("Postiz is not connected, so nothing is being published")
        else:
            try:
                bad = [a["name"] for a in await publisher.accounts() if a.get("reconnectSuggested")]
                warn += [f"Reconnect in Postiz: {', '.join(bad)}"] if bad else []
            except Exception as ex:
                warn.append(f"Postiz is not answering ({type(ex).__name__})")
        if self.db.setting("paused", False):
            warn.append("Publishing is paused")
        if warn:
            e.add_field(name="Needs attention", value="\n".join(f"• {w}" for w in warn), inline=False)
        await self.channel.send(embed=e, view=self.home_view())

    # chat ---------------------------------------------------------------------------------------------------
    async def on_message(self, m: discord.Message):
        if m.author.bot or not self.started or not self.in_studio(m.channel) or not is_approver(m.author):
            return
        vids = [a for a in m.attachments if (a.content_type or "").startswith("video/") or a.filename.lower().endswith((".mp4", ".mov", ".webm", ".mkv"))]
        try:
            if vids:
                return await self.take_clips(m, vids)
            if not m.content.strip():
                return
            async with m.channel.typing():
                await self.chat(m)
        except Exception as e:
            log.exception("chat failed")
            await m.reply(f"That did not work: {str(e)[:300]}")

    async def take_clips(self, m, vids):
        for a in vids:
            path = CLIPS / f"{a.id}{Path(a.filename).suffix.lower()}"
            await a.save(path)
            try:
                info = await asyncio.to_thread(video.probe, path)
            except ValueError as e:
                path.unlink(missing_ok=True)
                await m.reply(f"{a.filename}: {e}")
                continue
            clip = self.db.x("INSERT INTO clips(path,note,author,created_at) VALUES(?,?,?,?)", str(path), m.content.strip()[:500], str(m.author),
                             datetime.now(timezone.utc).isoformat(timespec="seconds")).lastrowid
            v = ui.View(timeout=86400)
            go, later = ui.Button(label="Make a post now", style=B.success, emoji="🎬"), ui.Button(label="Keep for later", emoji="📁")

            async def use(it, clip=clip):
                if not is_approver(it.user):
                    return await it.response.send_message("Only approvers can do that.", ephemeral=True)
                await it.response.edit_message(content="On it. The draft will appear in its own thread.", view=None)
                await self.use_clip(clip)

            async def keep(it):
                await it.response.edit_message(content="Saved under **My clips**.", view=None)
            go.callback, later.callback = use, keep
            v.add_item(go)
            v.add_item(later)
            long = " Only the first 90 seconds will be used." if info["seconds"] > 90 else ""
            await m.reply(f"Got **{a.filename}** ({info['seconds']:.0f}s).{long}", view=v)

    async def chat(self, m):
        item = next((i for i in reversed(self.db.by_status("review", "approved")) if i["thread_id"] == m.channel.id), None)
        kinds = "\n".join(f"{k}: {d}" for k, (_, _, d) in content.KINDS.items() if k != "clip")
        where = f'The message is in the thread of a draft titled "{item["title"]}" ({item["status"]}).' if item else "The message is in the main studio channel."
        r = await ask_json(f"""You run a content studio. Decide what this teammate wants. {where}
Message: {m.content[:1500]}

action: "create" to make a new post; "change" to revise the draft of this thread; "status" for what is waiting, scheduled or posted;
"publish" if they want to approve, schedule or post something; "chat" for anything else.
kind (for create), one of:
{kinds}
format: "image", "video" or "default". detail: for vocabulary the single word if given; for custom the full idea; for change the request; otherwise empty.
reply: one friendly sentence, only for "chat". You cannot publish or approve, so never claim that you did.""",
                           obj(action={"type": "string", "enum": ["create", "change", "status", "publish", "chat"]}, kind={"type": "string", "enum": [*[k for k in content.KINDS if k != "clip"], ""]},
                               format={"type": "string", "enum": ["image", "video", "default"]}, detail=str, reply=str), temperature=0.1)
        a = r["action"]
        if a == "change" and item and item["status"] == "review":
            class Shim:                        # the revise flow expects an interaction
                response = type("R", (), {"is_done": staticmethod(lambda: True)})
                followup = type("F", (), {"send": staticmethod(lambda text, **_: m.reply(text))})
            await m.add_reaction("🛠️")
            return await self.change_by_text(Shim, item, r["detail"] or m.content)
        if a == "create" and r["kind"]:
            kind = r["kind"]
            fmt = r["format"] if r["format"] != "default" and kind not in content.VIDEO_ONLY else pipeline.default_format(kind)
            choice = r["detail"].strip() or None
            if kind == "custom":
                choice = choice or m.content
            elif kind == "vocabulary" and choice and not re.fullmatch(r"[A-Za-z][A-Za-z-]{2,24}", choice):
                choice = None
            elif kind not in ("vocabulary", "relatable", "quiz"):
                choice = "web" if kind == "assistantship" and "web" in m.content.lower() else None
            await self.new_post(kind, fmt, choice)
            return await m.reply(f"Making: {label(kind)} ({fmt}). I'll open a thread for it.")
        if a == "status":
            return await m.reply(embed=self.home_embed(), view=self.home_view())
        if a == "publish":
            if item:
                return await m.reply("Please confirm with a button:", view=draft_view(item, "approve"))
            return await m.reply("Open the draft and press Approve, so nothing goes out by accident.", view=self.home_view())
        await m.reply((r["reply"] or "I can make posts, change drafts and show what's scheduled.")[:1900], view=self.home_view())

    async def close(self):
        for t in self.tasks:
            t.cancel()
        comfy.stop()
        await super().close()


def passed(now, hhmm, grace_hours=8) -> bool:
    """True from the given time until `grace_hours` later, so a restart catches up but stale jobs do not fire."""
    h, m = map(int, hhmm.split(":"))
    at = now.replace(hour=h, minute=m, second=0, microsecond=0)
    return at <= now < at + timedelta(hours=grace_hours)


def due(now, schedule) -> list[dict]:
    rows = schedule["daily"] + [s for s in schedule["weekly"] if s["day"] == DAYS[now.weekday()]]
    return [s | {"key": f"{now.date()}:{s['at']}:{s['kind']}"} for s in rows if passed(now, s["at"])]


def run():
    missing = [k for k in ("DISCORD_TOKEN", "DISCORD_CHANNEL_ID") if not env(k)]
    if missing:
        raise SystemExit(f"Set {' and '.join(missing)} in .env first (see README.md).")
    Studio().run(env("DISCORD_TOKEN"), root_logger=True)
