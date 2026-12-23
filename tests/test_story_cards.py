from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

from tools import story_cards as sc

TH = timezone(timedelta(hours=7))


def ev(title, impact, currency="USD", day=23, hour=20):
    return SimpleNamespace(title=title, currency=currency, impact=impact, forecast="1%", previous="",
                           when=datetime(2026, 12, day, hour, 30, tzinfo=TH))


def test_high_impact_survives_a_full_card():
    events = [ev(f"m{i}", "Medium", hour=i) for i in range(12)] + [ev("GDP", "High", hour=23), ev("x", "Low")]
    rows = sc.pick_events(events, date(2026, 12, 23))
    assert len(rows) == sc.MAX_ROWS and rows[-1].title == "GDP" and all(r.title != "x" for r in rows)


def test_quiet_day_says_so_and_names_the_next_release():
    html = sc.calendar_html(sc.CHANNELS["bl"], [ev("Bank Holiday", "Holiday", day=25), ev("CPI <m/m>", "High", day=29)],
                            date(2026, 12, 25))
    assert "วันนี้ไม่มีข่าวใหญ่" in html and "ธนาคารหยุด: USD" in html and "CPI &lt;m/m&gt;" in html


def test_channels_never_share_a_link():
    bl, mx = sc.CHANNELS["bl"], sc.CHANNELS["mooniex"]
    assert bl.line_url != mx.line_url and bl.line_id != mx.line_id
    html = sc.calendar_html(bl, [], date(2026, 12, 23))
    assert "mooniex" not in html.lower()
