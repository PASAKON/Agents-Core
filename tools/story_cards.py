#!/usr/bin/env python3
"""Make TikTok Story images (1080x1920 PNG): the join card (QR + @ID) and the news calendar of the day.

    bash scripts/hub/org-python.sh tools/story_cards.py join --channel bl --variant 0 --out DIR
    bash scripts/hub/org-python.sh tools/story_cards.py calendar --channel bl [--date 2026-12-24] --out DIR

No model, no paid call. The calendar is the ForexFactory feed the LINE posts already read. It only makes images;
it posts nothing. Each channel shows its own link only: a BL card never carries a MoonieX link, nor the reverse.
"""
from __future__ import annotations

import argparse
import base64
from dataclasses import dataclass
from datetime import date, timedelta
from html import escape
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "line_autopost"))

FONT_DIR = ROOT / "assets" / "fonts"
_FONT_FACE_CACHE: str | None = None


def _font_face_css() -> str:
    """Embed local OFL IBM Plex Sans Thai TTFs as base64 data URIs (cached once)."""
    global _FONT_FACE_CACHE
    if _FONT_FACE_CACHE is not None:
        return _FONT_FACE_CACHE
    reg_b64 = base64.b64encode((FONT_DIR / "IBMPlexSansThai-Regular.ttf").read_bytes()).decode("ascii")
    semi_b64 = base64.b64encode((FONT_DIR / "IBMPlexSansThai-SemiBold.ttf").read_bytes()).decode("ascii")
    rules = [
        f"@font-face{{font-family:'IBMPlexSansThaiLocal';font-style:normal;font-weight:400;"
        f"src:url(data:font/ttf;base64,{reg_b64}) format('truetype')}}"
    ]
    for weight in (600, 700, 800):
        rules.append(
            f"@font-face{{font-family:'IBMPlexSansThaiLocal';font-style:normal;font-weight:{weight};"
            f"src:url(data:font/ttf;base64,{semi_b64}) format('truetype')}}"
        )
    _FONT_FACE_CACHE = "".join(rules)
    return _FONT_FACE_CACHE

W, H = 1080, 1920
MAX_ROWS = 7
QR_MAX = 640  # px, quiet zone included
WEEKDAYS = ("จันทร์", "อังคาร", "พุธ", "พฤหัสบดี", "ศุกร์", "เสาร์", "อาทิตย์")
MONTHS = ("ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.", "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค.")


@dataclass(frozen=True)
class Channel:
    brand: str
    line_id: str
    line_url: str
    background: str
    accents: tuple[str, ...]


CHANNELS = {
    "bl": Channel("BLACK LIQUIDITY", "@484hmkqs", "https://lin.ee/oROTLsv", "#08090D", ("#D3202F", "#C9A24B", "#D9DCE3")),
    "mooniex": Channel("MoonieX", "@mooniex", "https://line.me/R/ti/p/@mooniex", "#0B1026",
                       ("#8B7BFF", "#F2C14E", "#4FC3F7")),
}

CSS = """
*{margin:0;box-sizing:border-box}
body{width:1080px;height:1920px;background:BG;color:#F4F5F7;font-family:'IBMPlexSansThaiLocal','Noto Sans Thai',sans-serif;
 display:flex;flex-direction:column;align-items:center;justify-content:center;padding:250px 80px 330px}
.brand{font-weight:800;font-size:44px;letter-spacing:6px;color:ACCENT}
h1{font-weight:800;font-size:84px;line-height:1.35;text-align:center;margin-top:14px}
.sub{font-size:42px;color:#AEB4C0;margin-top:10px;text-align:center}
.frame{margin-top:60px;padding:34px;border:3px solid ACCENT;border-radius:36px}
.qr{background:#fff;border-radius:18px;display:block}
.id{margin-top:44px;font-weight:800;font-size:92px;letter-spacing:1px}
table{width:100%;margin-top:56px;border-collapse:collapse}
td{padding:24px 0;border-top:2px solid #ffffff1f;vertical-align:middle}
.t{width:170px;font-weight:800;font-size:50px}
.c{width:120px;font-weight:700;font-size:36px;color:#AEB4C0}
.e{font-size:38px;font-weight:600;line-height:1.35}.e small{display:block;font-size:30px;font-weight:400;color:#AEB4C0}
.dot{display:inline-block;width:20px;height:20px;border-radius:50%;margin-right:16px}
.quiet{margin-top:70px;padding:50px;border:3px solid ACCENT;border-radius:36px;font-size:50px;line-height:1.5;text-align:center;width:100%}
.next{margin-top:44px;font-size:36px;color:#AEB4C0;text-align:center;line-height:1.5}
"""


def page(ch: Channel, accent: str, body: str) -> str:
    css = _font_face_css() + CSS.replace("BG", ch.background).replace("ACCENT", accent)
    return f'<!doctype html><html lang="th"><meta charset="utf-8"><style>{css}</style><body>{body}</body></html>'


def join_html(ch: Channel, variant: int) -> str:
    import segno

    code = segno.make(ch.line_url, error="q", micro=False)
    # Whole pixels per module: a stretched code has soft edges that some phone readers miss.
    qr = code.png_data_uri(scale=QR_MAX // code.symbol_size(border=4)[0], border=4, dark="#000", light="#fff")
    return page(ch, ch.accents[variant % len(ch.accents)], f"""
<div class="brand">{escape(ch.brand)}</div><h1>ทักเราใน LINE</h1>
<div class="frame"><img class="qr" src="{qr}"></div><div class="id">{escape(ch.line_id)}</div>
<div class="sub">แคปจอนี้แล้วเปิดสแกนใน LINE<br>หรือค้นหาจาก ID ด้านบน</div>""")


def thai_date(d: date) -> str:
    return f"{WEEKDAYS[d.weekday()]} {d.day} {MONTHS[d.month - 1]} {d.year + 543}"


def pick_events(events: list, day: date) -> list:
    """The day's rows: every high-impact release plus medium-impact USD, in time order; high impact survives a full card."""
    rows = [e for e in events if e.when.date() == day
            and (e.impact == "High" or (e.impact == "Medium" and e.currency == "USD"))]
    rows.sort(key=lambda e: (e.impact != "High", e.when))
    return sorted(rows[:MAX_ROWS], key=lambda e: e.when)


def next_big(events: list, day: date):
    later = [e for e in events if e.when.date() > day and e.impact == "High" and e.currency == "USD"]
    return min(later, key=lambda e: e.when, default=None)


def calendar_html(ch: Channel, events: list, day: date, variant: int = 0) -> str:
    rows = pick_events(events, day)
    holidays = sorted({e.currency for e in events if e.when.date() == day and e.impact == "Holiday"})
    head = f'<div class="brand">{escape(ch.brand)}</div><h1>ปฏิทินข่าววันนี้</h1><div class="sub">{thai_date(day)} | เวลาไทย</div>'
    if rows:
        trs = []
        for e in rows:
            numbers = " | ".join(f"{k} {escape(v)}" for k, v in (("คาด", e.forecast), ("ครั้งก่อน", e.previous)) if v)
            color = "#FF3B3B" if e.impact == "High" else "#FF9F1C"
            trs.append(f'<tr><td class="t">{e.when:%H:%M}</td><td class="c">{escape(e.currency)}</td><td class="e">'
                       f'<span class="dot" style="background:{color}"></span>{escape(e.title)}<small>{numbers}</small></td></tr>')
        body = f"<table>{''.join(trs)}</table>"
    else:
        body = '<div class="quiet">วันนี้ไม่มีข่าวใหญ่</div>'
    notes = []
    if holidays:
        notes.append("ธนาคารหยุด: " + ", ".join(map(escape, holidays)))
    if not rows and (n := next_big(events, day)):
        notes.append(f"ข่าวใหญ่ถัดไป: {escape(n.title)}<br>{thai_date(n.when.date())} {n.when:%H:%M}")
    return page(ch, ch.accents[variant % len(ch.accents)], head + body + f'<div class="next">{"<br>".join(notes)}</div>')


def render(html: str, out: Path) -> Path:
    from playwright.sync_api import sync_playwright

    out.parent.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chromium", args=["--no-sandbox"])
        try:
            pg = browser.new_page(viewport={"width": W, "height": H})
            pg.set_content(html)
            pg.evaluate("() => document.fonts.ready")
            if pg.evaluate("document.documentElement.scrollHeight") > H:
                raise RuntimeError(f"the card is taller than {H}px; nothing written")
            pg.screenshot(path=str(out))
        finally:
            browser.close()
    return out


def load_events(day: date) -> list:
    """Events of `day`'s week, plus next week's when that feed is up (for the "next big release" line)."""
    import gen_week

    events, _, _ = gen_week.load_calendar([day], gen_week.today_th())
    try:
        more, _, _ = gen_week.load_calendar([day + timedelta(7 - day.weekday())], gen_week.today_th())
    except gen_week.SetupError:
        more = []
    return list({(e.title, e.currency, e.when): e for e in events + more}.values())


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("card", choices=("join", "calendar"))
    ap.add_argument("--channel", choices=sorted(CHANNELS), required=True)
    ap.add_argument("--variant", type=int, default=0, help="accent colour, for rotation")
    ap.add_argument("--date", type=date.fromisoformat)
    ap.add_argument("--out", type=Path, required=True, help="folder for the PNG")
    a = ap.parse_args(argv)
    ch = CHANNELS[a.channel]
    if a.card == "join":
        print(render(join_html(ch, a.variant), a.out / f"{a.channel}-join-{a.variant}.png"))
    else:
        import gen_week

        day = a.date or gen_week.today_th()
        print(render(calendar_html(ch, load_events(day), day, a.variant), a.out / f"{a.channel}-calendar-{day}.png"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
