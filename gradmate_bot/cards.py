"""Brand cards: HTML rendered by a local headless Chromium. Text is escaped and shrinks to fit."""
import base64
import html
from pathlib import Path

from playwright.async_api import async_playwright

from .config import ASSETS

SIZES = {"image": (1080, 1350), "video": (1080, 1920)}


def uri(b: bytes, mime="image/png"):
    return f"data:{mime};base64,{base64.b64encode(b).decode()}"


CSS = """
@font-face{font-family:Inter;src:url(%(font)s);font-weight:100 900}
*{box-sizing:border-box;margin:0}
html{font-size:calc(16px*var(--k,1))}
body{width:%(w)dpx;height:%(h)dpx;font-family:Inter,'Hind Siliguri','Noto Sans Bengali','Noto Color Emoji',sans-serif;background:#FBFAF7;color:#15130E;overflow:hidden}
.page{width:100%%;height:100%%;display:flex;flex-direction:column}
.pic{flex:0 0 40%%;background-size:cover;background-position:center}
.main{flex:1;min-height:0;display:flex;flex-direction:column;justify-content:center;gap:2.2rem;padding:%(top)dpx 76px 20px}
.pic+.main{padding-top:40px}
.main{margin-bottom:26px}
.chips{display:flex;gap:14px;flex-wrap:wrap}
.chip{font-size:1.75rem;font-weight:700;background:#F2811E;color:#15130E;padding:.55rem 1.3rem;border-radius:12px}
.badge{font-size:1.75rem;font-weight:700;background:#12805C;color:#fff;padding:.55rem 1.3rem;border-radius:12px}
h1{font-size:5rem;line-height:1.06;font-weight:800;letter-spacing:-.025em;text-wrap:balance;overflow-wrap:anywhere}
.word h1{font-size:6.6rem}.word .chip{align-self:flex-start}
.sub{font-size:2.3rem;color:#5F594B;font-weight:500}
.body{font-size:2.6rem;line-height:1.36;font-weight:500;color:#2E2A20}
.facts{display:grid;grid-template-columns:auto 1fr;gap:.9rem 2rem;font-size:2.2rem;line-height:1.3}
.facts dt{color:#5F594B}.facts dd{font-weight:700}
ul{list-style:none;padding:0;display:grid;gap:1.1rem;font-size:2.25rem;line-height:1.3}
li{display:flex;gap:1.1rem}li svg{flex:0 0 2.3rem;height:2.3rem;margin-top:.3rem}
.quote{font-size:2.35rem;line-height:1.4;color:#5F594B;border-top:3px solid #ECE7DC;padding-top:2rem}
.rows{display:grid}.row{display:flex;gap:1.6rem;align-items:baseline;border-top:3px solid #ECE7DC;padding:1.35rem 0;font-size:2.1rem;line-height:1.28}
.row b{flex:1;font-weight:700}.row small{display:block;font-size:1.75rem;color:#5F594B;font-weight:500}
.row .date{color:#12805C;font-weight:700;white-space:nowrap}.row .mark{color:#C25F08;font-weight:800}
.photo{width:17rem;height:17rem;border-radius:50%%;object-fit:cover;border:8px solid #F2811E}
.foot{flex:none;display:flex;justify-content:space-between;align-items:center;gap:30px;padding:0 76px %(bottom)dpx;font-size:27px;font-weight:600;color:#5F594B}
.foot img{height:88px;margin-left:-8px}.foot .src{font-size:23px;font-weight:500;line-height:1.35;text-align:right;max-width:640px}
.cta{background:#12805C;color:#fff;align-items:flex-start;justify-content:center;gap:56px;padding:90px}
.cta img{width:460px;margin-left:-20px}.cta h1{font-size:6rem}.cta .link{font-size:3rem;font-weight:800;background:#F2811E;color:#15130E;padding:1.2rem 2.2rem;border-radius:16px}
"""
CHECK = '<svg viewBox="0 0 24 24" fill="none" stroke="#12805C" stroke-width="3.4" stroke-linecap="round" stroke-linejoin="round"><path d="M4 12.5l5.2 5.2L20 7"/></svg>'


def page_html(s: dict, size, assets: dict) -> str:
    w, h = size
    tall = h > 1500          # keep clear of the Shorts/Reels interface
    css = CSS % dict(font=uri((ASSETS / "fonts/Inter.ttf").read_bytes(), "font/ttf"), w=w, h=h, top=200 if tall else 80, bottom=300 if tall else 56)
    e = lambda k: html.escape(str(s.get(k) or ""))
    logo = lambda name: uri((ASSETS / f"brand/{name}.png").read_bytes())
    if s["layout"] == "cta":
        body = f'<div class="page cta"><img src="{logo("logo-on-dark")}"><h1>{e("headline")}</h1><div class="link">{e("link")}</div></div>'
        return f"<!doctype html><meta charset=utf-8><style>{css}</style><body>{body}"
    p = []
    if s.get("photo") and assets.get(s["photo"]):
        p.append(f'<img class="photo" src="{uri(assets[s["photo"]])}">')
    chips = "".join(f'<span class="{c}">{e(c)}</span>' for c in ("chip", "badge") if s.get(c))
    if chips:
        p.append(f'<div class="chips">{chips}</div>')
    p.append(f"<h1>{e('headline')}</h1>")
    if s.get("sub"):
        p.append(f'<div class="sub">{e("sub")}</div>')
    if s.get("facts"):
        p.append("<dl class=facts>" + "".join(f"<dt>{html.escape(k)}</dt><dd>{html.escape(v)}</dd>" for k, v in s["facts"]) + "</dl>")
    if s.get("body"):
        p.append(f'<div class="body">{e("body")}</div>')
    if s.get("bullets"):
        p.append("<ul>" + "".join(f"<li>{CHECK}<span>{html.escape(b)}</span></li>" for b in s["bullets"]) + "</ul>")
    if s.get("rows"):
        p.append("<div class=rows>" + "".join(
            "<div class=row>" + (f"<span class=mark>{html.escape(r['mark'])}</span>" if r.get("mark") else "")
            + f"<b>{html.escape(r['title'])}" + (f"<small>{html.escape(r['meta'])}</small>" if r.get("meta") else "") + "</b>"
            + (f"<span class=date>{html.escape(r['date'])}</span>" if r.get("date") else "") + "</div>" for r in s["rows"]) + "</div>")
    if s.get("quote"):
        p.append(f'<div class="quote">“{e("quote")}”</div>')
    pic = ""
    if s.get("image") and assets.get(s["image"]):
        pic = f'<div class="pic" style="background-image:url({uri(assets[s["image"]])})"></div>'
    right = f'<span class="src">{e("foot")}</span>' if s.get("foot") else f"<span>{e('link') or 'gradmate.ai'}</span>"
    return (f'<!doctype html><meta charset=utf-8><style>{css}</style><body><div class="page {s["layout"]}">{pic}<div class="main">{"".join(p)}</div>'
            f'<div class="foot"><img src="{logo("logo-on-light")}">{right}</div></div>')


FIT = """()=>{const m=document.querySelector('.main')||document.querySelector('.cta');const big=document.querySelector('.text,.list,.word');
let k=big?1.25:1;document.documentElement.style.setProperty('--k',k);
const over=()=>m.scrollHeight>m.clientHeight+1||m.scrollWidth>m.clientWidth+1||[...m.querySelectorAll('h1')].some(h=>h.scrollWidth>h.clientWidth+1);
while(over()&&k>.5){k-=.03;document.documentElement.style.setProperty('--k',k)}return [k,over()]}"""


async def render(slides: list[dict], fmt: str, outdir: Path, assets: dict | None = None) -> list[Path]:
    """assets maps names used in slides ('background', 'mentor') to image bytes."""
    size, out = SIZES[fmt], []
    async with async_playwright() as p:
        b = await p.chromium.launch()
        try:
            page = await b.new_page(viewport={"width": size[0], "height": size[1]})
            for i, s in enumerate(slides):
                await page.set_content(page_html(s, size, assets or {}), wait_until="load")
                await page.evaluate("document.fonts.ready.then(()=>1)")
                k, over = await page.evaluate(FIT)
                if over:
                    raise RuntimeError(f"Slide {i + 1} has too much text to fit")
                out.append(outdir / f"slide{i + 1}.png")
                await page.screenshot(path=str(out[-1]))
        finally:
            await b.close()
    return out


async def overlay(text: str, still: bytes | None, size, out: Path) -> Path:
    """The word over a scene picture (or on transparent, to lay over video)."""
    bg = f"background:url({uri(still)}) center/cover" if still else ""
    doc = f"""<!doctype html><meta charset=utf-8><style>@font-face{{font-family:Inter;src:url({uri((ASSETS / 'fonts/Inter.ttf').read_bytes(), 'font/ttf')});font-weight:100 900}}
body{{margin:0;width:{size[0]}px;height:{size[1]}px;{bg};display:flex;align-items:flex-end;justify-content:center}}
h1{{font:900 112px/1.02 Inter,'Noto Color Emoji';letter-spacing:-.03em;color:#15130E;background:#F2811E;padding:26px 44px;border-radius:24px;margin:0 60px {430 if size[1] > 1500 else 110}px;text-align:center;max-width:940px;text-wrap:balance}}</style>
<h1>{html.escape(text)}</h1><script>const h=document.querySelector('h1');let s=112;while(h.scrollWidth>h.clientWidth&&s>40){{s-=4;h.style.fontSize=s+'px'}}</script>"""
    async with async_playwright() as p:
        b = await p.chromium.launch()
        try:
            page = await b.new_page(viewport={"width": size[0], "height": size[1]})
            await page.set_content(doc, wait_until="load")
            await page.evaluate("document.fonts.ready.then(()=>1)")
            await page.screenshot(path=str(out), omit_background=True)
        finally:
            await b.close()
    return out
