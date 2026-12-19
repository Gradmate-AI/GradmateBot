import asyncio
import json
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from gradmate_bot import bot, pipeline, publisher, sources, video, voice
from gradmate_bot.config import TZ, require_local
from gradmate_bot.db import DB


@pytest.fixture
def db(tmp_path):
    return DB(tmp_path / "t.db")


def ready(db, tmp_path, fmt="video", **kw):
    f = tmp_path / "m.mp4"
    f.write_bytes(b"x")
    i = db.create("vocabulary", fmt, title="WORD | GradMate #Shorts", caption="Hook line\n\nBody https://gradmate.ai/x\n\n#A #B #C #D", media=[str(f)], data={"script": {"ai_media": True}}, **kw)
    db.move(i["id"], "review")
    db.move(i["id"], "approved")
    db.move(i["id"], "publishing")
    return db.get(i["id"])


# --- local models only ---
def test_remote_model_endpoints_are_refused():
    assert require_local("http://127.0.0.1:11434/") == "http://127.0.0.1:11434"
    for bad in ("https://93.184.216.34/v1", "http://10.0.0.5:8188"):
        with pytest.raises(RuntimeError):
            require_local(bad)


# --- state machine ---
def test_status_moves_once_and_only_where_allowed(db):
    i = db.create("tip", "image")["id"]
    assert not db.move(i, "approved")
    assert db.move(i, "review")
    assert db.move(i, "approved")
    assert db.move(i, "publishing", frm="approved")
    assert not db.move(i, "publishing", frm="approved")     # a second worker or click loses
    assert not db.move(i, "rejected")


def test_failed_source_can_be_used_again(db):
    i = db.create("assistantship", "image", source_key="k")["id"]
    assert db.used_keys("assistantship") == {"k"}
    db.move(i, "failed")
    assert db.used_keys("assistantship") == set()


# --- facts ---
def test_invented_numbers_are_rejected():
    sources.guard_numbers("Up to 4 years, $30,000", "funded for 4 years at $30,000.")
    with pytest.raises(ValueError):
        sources.guard_numbers("A $45,000 stipend", "a stipend for 4 years")


def test_closed_and_stale_positions_are_skipped():
    now = datetime(2026, 12, 19, tzinfo=timezone.utc)
    row = lambda dl, made: {"deadline": dl, "created": made}
    assert sources.open_now(row("2027-02-14T00:00:00.000Z", "2025-01-01T00:00:00Z"), now)
    assert not sources.open_now(row("2026-12-15T00:00:00.000Z", "2026-12-03T00:00:00Z"), now)
    assert not sources.open_now(row("2023-11-15T00:00:00.000Z", "2026-12-03T00:00:00Z"), now)
    assert not sources.open_now(row(None, "2026-08-01T00:00:00Z"), now)
    assert not sources.open_now(row(None, None), now)


# --- time ---
def test_parse_when():
    now = datetime(2026, 12, 19, 16, 0, tzinfo=TZ)          # a Saturday
    f = lambda s: bot.parse_when(s, now).strftime("%Y-%m-%d %H:%M")
    assert f("18:30") == "2026-12-19 18:30"
    assert f("9:00") == "2026-12-20 09:00"
    assert f("tomorrow 9:00 pm") == "2026-12-20 21:00"
    assert f("sat 10:00") == "2026-12-26 10:00"
    assert f("sat 18:00") == "2026-12-19 18:00"
    assert f("2026-12-24 12:05am") == "2026-12-24 00:05"
    for bad in ("later", "25:00", "2026-01-01 10:00", "today 9:00", "blursday 10:00", "13:00 pm"):
        with pytest.raises(ValueError):
            bot.parse_when(bad, now)


def test_schedule_catches_up_but_not_forever():
    s = {"daily": [{"at": "07:00", "kind": "tip", "format": "image"}], "weekly": [{"day": "sat", "at": "07:40", "kind": "roundup", "format": "video"}]}
    kinds = lambda h, d=19: [x["kind"] for x in bot.due(datetime(2026, 12, d, h, 45, tzinfo=TZ), s)]
    assert kinds(6) == [] and kinds(7) == ["tip", "roundup"] and kinds(12) == ["tip", "roundup"] and kinds(16) == [] and kinds(7, 20) == ["tip"]


def test_slots_hold_one_post_each(db):
    a, b = bot.next_slots(db, 2)
    i = db.create("tip", "image")["id"]
    db.move(i, "review")
    db.move(i, "approved", scheduled_for=a.astimezone(timezone.utc).isoformat())
    assert bot.next_slots(db)[0] == b


# --- publishing against a stand-in Postiz ---
class FakePostiz(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def reply(self, code, data):
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        st = self.server.st
        if self.path.startswith("/integrations"):
            return self.reply(200, st["accounts"])
        self.reply(200, {"posts": [{"id": k, "state": v, "releaseURL": f"https://s/{k}"} for k, v in st["state"].items()]})

    def do_POST(self):
        st = self.server.st
        body = self.rfile.read(int(self.headers["Content-Length"]))
        assert self.headers["Authorization"] == "key"
        if self.path == "/upload":
            return self.reply(201, {"id": "m1", "path": "http://x/m.mp4"})
        p = json.loads(body)["posts"][0]
        st["sent"].append(p)
        code = st["codes"].get(p["integration"]["id"], 201)
        if code == "hang":
            return self.connection.close()
        if code != 201:
            return self.reply(code, {"msg": "no"})
        pid = f"p{len(st['sent'])}"
        st["state"][pid] = "QUEUE"
        self.reply(201, [{"postId": pid, "integration": p["integration"]["id"]}])


@pytest.fixture
def postiz(monkeypatch):
    srv = HTTPServer(("127.0.0.1", 0), FakePostiz)
    srv.st = {"accounts": [{"id": "yt", "identifier": "youtube", "name": "YT", "disabled": False}, {"id": "x", "identifier": "x", "name": "X", "disabled": False},
                           {"id": "off", "identifier": "facebook", "name": "FB", "disabled": True}], "sent": [], "state": {}, "codes": {}}
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("POSTIZ_URL", f"http://127.0.0.1:{srv.server_port}")
    monkeypatch.setenv("POSTIZ_API_KEY", "key")
    yield srv.st
    srv.shutdown()


def test_publish_then_confirm(db, tmp_path, postiz):
    item = asyncio.run(publisher.publish(db, ready(db, tmp_path)))
    assert item["status"] == "publishing" and [p["integration"]["id"] for p in postiz["sent"]] == ["yt", "x"]
    yt, x = postiz["sent"]
    assert yt["settings"]["__type"] == "youtube" and yt["settings"]["made_with_ai"] and yt["value"][0]["image"] == [{"id": "m1", "path": "http://x/m.mp4"}]
    assert len(x["value"][0]["content"]) <= 270 and "https://gradmate.ai/x" in x["value"][0]["content"]
    assert asyncio.run(publisher.confirm(db)) == []
    for k in postiz["state"]:
        postiz["state"][k] = "PUBLISHED"
    assert asyncio.run(publisher.confirm(db)) == [item["id"]]
    assert db.get(item["id"])["status"] == "posted" and db.pubs(item["id"])[0]["url"].startswith("https://s/")


def test_retry_only_touches_accounts_that_certainly_failed(db, tmp_path, postiz):
    postiz["codes"] = {"x": 400, "yt": "hang"}
    item = asyncio.run(publisher.publish(db, ready(db, tmp_path)))
    assert {p["integration_id"]: p["status"] for p in db.pubs(item["id"])} == {"yt": "unknown", "x": "failed"}
    assert item["status"] == "partial"
    postiz["codes"], postiz["sent"][:] = {}, []
    assert db.move(item["id"], "publishing")
    asyncio.run(publisher.publish(db, db.get(item["id"])))
    assert [p["integration"]["id"] for p in postiz["sent"]] == ["x"]


def test_images_do_not_go_to_youtube_and_targets_are_respected(db, tmp_path, postiz):
    asyncio.run(publisher.publish(db, ready(db, tmp_path, "image")))
    assert [p["integration"]["id"] for p in postiz["sent"]] == ["x"]
    postiz["sent"].clear()
    asyncio.run(publisher.publish(db, ready(db, tmp_path, targets=["yt"])))
    assert [p["integration"]["id"] for p in postiz["sent"]] == ["yt"]


def test_restart_mid_send_never_resends(db, tmp_path, postiz):
    item = ready(db, tmp_path)
    db.set_pub(item["id"], {"id": "yt", "identifier": "youtube", "name": "YT"}, "sending")
    publisher.recover(db)
    assert db.get(item["id"])["status"] == "partial" and db.pubs(item["id"])[0]["status"] == "unknown"
    untouched = ready(db, tmp_path)
    publisher.recover(db)
    assert db.get(untouched["id"])["status"] == "approved"


def test_publish_with_postiz_down_fails_cleanly(db, tmp_path, monkeypatch):
    monkeypatch.setenv("POSTIZ_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("POSTIZ_API_KEY", "key")
    item = asyncio.run(publisher.publish(db, ready(db, tmp_path)))
    assert item["status"] == "failed" and "Nothing was sent" in item["error"] and not db.pubs(item["id"])


# --- versions, captions, views ---
def test_branches_keep_history(db):
    i = db.create("vocabulary", "video", source_key="jaded", data={"topic": {"word": "jaded"}, "script": {"title": "a"}, "note": "old"})
    n = pipeline.branch(db, i, "words", "funnier")
    assert n["root_id"] == i["id"] and n["data"]["note"] == "funnier" and n["data"]["topic"] and n["source_key"] == "jaded"
    assert pipeline.branch(db, n, "format")["format"] == "image" and "note" not in pipeline.branch(db, n, "format")["data"]
    t = pipeline.branch(db, n, "topic")
    assert t["source_key"] is None and "topic" not in t["data"] and len(db.versions(i["id"])) == 5


def test_caption_timing_covers_the_line():
    c = voice.chunks("One two three, four five six seven eight nine.", 4.0, 1.0)
    assert c[0][0] == 1.0 and abs(c[-1][1] - 5.0) < 1e-6 and " ".join(x[2] for x in c) == "One two three, four five six seven eight nine."
    assert video.ts(3661.239) == "1:01:01.24"


def test_every_button_has_a_handler(db):
    async def collect():
        seen = set()
        for status in bot.STATUS:
            for kind in ("vocabulary", "clip", "custom", "mentor"):
                for fmt in ("image", "video"):
                    item = {"id": 1, "status": status, "kind": kind, "format": fmt, "media": ["x"], "data": {"script": {"scene": {}, "background": "b"}}}
                    for step in ("main", "approve", "change"):
                        v = bot.draft_view(item, step)
                        if v:
                            assert len(v.to_components()) <= 5
                            seen |= {("do_", c.action) for c in v.children}
        seen |= {("home_", c.action) for c in bot.Studio.home_view(None).children}
        return seen
    for prefix, action in asyncio.run(collect()):
        assert callable(getattr(bot.Studio, prefix + action, None)), prefix + action


def test_quotes_must_be_in_the_source():
    sources.need_quote("up to 4 years of support", "Up to **4 years** of support.")
    with pytest.raises(ValueError):
        sources.need_quote("tuition covered", "Prior funding experience is required.")


def test_listings_without_an_offer_of_funding_do_not_qualify():
    assert sources.FUNDED.search("Graduate stipend provided") and sources.FUNDED.search("a fully-funded PhD")
    assert not sources.FUNDED.search("Prior funding experience is required")


def test_postdocs_are_not_student_positions():
    row = lambda t, s="": {"title": t, "summary": s}
    assert not sources.for_students(row("AToUT Postdoctoral Fellowship 2027", "for researchers with a PhD"))
    assert sources.for_students(row("2 Postdoctoral Researchers and 3 Doctoral Students"))
    assert sources.for_students(row("PhD in Food Safety"))


def test_captions_are_escaped_and_highlighted(tmp_path):
    t = video.write_ass([(0, 1, "hi {\\b1}there\nfriend")], tmp_path / "a.ass").read_text().splitlines()[-1]
    assert t.endswith("HI  B1 THERE {\\c&H1E81F2&}FRIEND") or t.endswith("HI B1 THERE {\\c&H1E81F2&}FRIEND")


def test_finished_ads_are_offered_once(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "ADS", tmp_path)
    (tmp_path / "a.mp4").write_bytes(b"x")
    (tmp_path / "a.srt").write_text("1\n00:00:00,350 --> 00:00:01,010\nApplying to grad\n\n2\n00:00:01,010 --> 00:00:02,160\nschool?\n")
    a = sources.ad(set())
    assert a["key"] == "a.mp4" and a["transcript"] == "Applying to grad school?"
    with pytest.raises(sources.NothingToPost):
        sources.ad({"a.mp4"})


def test_title_has_one_credit():
    from gradmate_bot.content import titled
    assert titled("Obsequious? 🐱 | GradMate #Shorts", "| GradMate #Shorts") == "Obsequious? 🐱 | GradMate #Shorts"
    assert titled("Meet Atlas") == "Meet Atlas | GradMate"
    assert titled("LACONIC: The Penguin | 🐧 | GradMate #Shorts") == "LACONIC: The Penguin 🐧 | GradMate"


def test_brand_name_is_corrected_in_transcripts():
    assert voice.BRAND.sub("GradMate", " Gradbed AI") == " GradMate AI" and voice.BRAND.sub("GradMate", "a graduate school") == "a graduate school"


def test_fact_checker_tells_paraphrase_from_error():
    """Uses the local model; skipped when Ollama is not running."""
    import httpx
    from gradmate_bot.llm import fact_check
    try:
        httpx.get("http://127.0.0.1:11434/api/tags", timeout=2)
    except httpx.HTTPError:
        pytest.skip("Ollama is not running")
    src = "A USDA NIFA-funded PhD focused on food traceability readiness, safety and industry outreach. GRE scores are required. Prior funding experience is required."
    asyncio.run(fact_check(["USDA-funded PhD on food traceability", "You will need GRE scores"], src))
    with pytest.raises(ValueError):
        asyncio.run(fact_check(["Funding is offered for prior experience"], src))
    with pytest.raises(ValueError):
        asyncio.run(fact_check(["GRE scores are waived"], src))


def test_reposts_are_merged_but_two_jobs_from_one_lab_are_not():
    row = lambda t, e="p@u.edu": {"title": t, "contactEmail": e}
    assert sources.same_position(row("USDA NIFA-Funded PhD Position in Food Traceability, Safety"), row("PhD in Food Safety and Traceability (USDA)"))
    assert not sources.same_position(row("PhD in Food Safety"), row("Masters in Robotics Control"))
    assert not sources.same_position(row("PhD in Food Safety", None), row("PhD in Food Safety", None))
