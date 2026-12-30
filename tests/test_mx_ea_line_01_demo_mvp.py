"""MX-EA-LINE-01 Clickable Mobile MVP Demo verification tests."""

from __future__ import annotations

from pathlib import Path

DEMO_DIR = Path(__file__).resolve().parent.parent / "prototypes" / "mx-ea-line-01" / "demo"
DEMO_HTML = DEMO_DIR / "index.html"
DEMO_README = DEMO_DIR / "README.md"


def test_clickable_mvp_demo_is_self_contained_and_offline():
    assert DEMO_HTML.exists()
    assert DEMO_README.exists()
    html = DEMO_HTML.read_text(encoding="utf-8")

    # Zero external CDN or live endpoint references
    assert "http://" not in html
    assert "https://" not in html
    assert "no-store" in html

    # Hard DEMO & privacy markings
    assert "DEMO · FAKE DATA ONLY" in html
    assert "ห้ามส่งรหัสผ่าน MT5 ในแชท" in html
    assert "ไม่มีรหัสผ่าน VPS หรือ Remote link ถาวร" in html
    assert "VIP 18" in html
    assert "ห้ามบวกซ้ำ" in html
    assert "ยังไม่มีข้อมูล" in html
    assert "replyToken-only" in html

    # Full clickable flow labels
    for required in (
        "บริการ",
        "ภาพรวม",
        "บัญชีของฉัน",
        "สถานะ EA",
        "พักเปิดไม้ใหม่",
        "ทำงานต่อ",
        "ความเสี่ยง",
        "ติดต่อแอดมิน",
        "Buy",
        "Close All",
        "#ติดต่อแอดมิน",
        "ns=mxea.v1",
        "Heartbeat &gt;180s",
        "Kill-Switch",
        "offline_stale",
        "acknowledged",
        "cancelled",
        "expired",
        "richmenu-vip-old",
        "Account A (DEMO)",
        "Account B (DEMO)",
    ):
        assert required in html, f"missing required MVP label/flow: {required}"
