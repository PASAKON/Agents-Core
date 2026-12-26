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


def test_embedded_thai_fonts_and_zero_banned_typography_chars():
    event = SimpleNamespace(
        title="NFP",
        currency="USD",
        impact="High",
        forecast="180K",
        previous="150K",
        when=datetime(2026, 12, 23, 20, 30, tzinfo=TH),
    )
    join_doc = sc.join_html(sc.CHANNELS["bl"], 0)
    cal_doc = sc.calendar_html(sc.CHANNELS["bl"], [event], date(2026, 12, 23))

    for doc in (join_doc, cal_doc):
        assert "@font-face" in doc
        assert "data:font/ttf;base64," in doc
        assert "'IBMPlexSansThaiLocal'" in doc
        for weight in ("font-weight:400", "font-weight:600", "font-weight:700", "font-weight:800"):
            assert weight in doc
        assert "\u00b7" not in doc  # middle dot
        assert "\u2014" not in doc  # em dash
        assert "\u2013" not in doc  # en dash

    assert "เวลาไทย" in cal_doc
    assert "| เวลาไทย" in cal_doc
    assert "คาด 180K | ครั้งก่อน 150K" in cal_doc


def test_render_awaits_fonts_ready_arrow_function():
    from pathlib import Path

    src = Path(sc.__file__).read_text(encoding="utf-8")
    assert 'pg.evaluate("() => document.fonts.ready")' in src
