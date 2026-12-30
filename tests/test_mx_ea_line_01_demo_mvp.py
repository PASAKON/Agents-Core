"""MX-EA-LINE-01 Clickable Mobile MVP Demo & MoonieX Brand-Truth verification tests."""

from __future__ import annotations

from pathlib import Path

PROTO_ROOT = Path(__file__).resolve().parent.parent / "prototypes" / "mx-ea-line-01"
DEMO_DIR = PROTO_ROOT / "demo"
DEMO_HTML = DEMO_DIR / "index.html"
DEMO_README = DEMO_DIR / "README.md"
LIFF_CSS = PROTO_ROOT / "liff" / "styles.css"

BANNED_OFF_BRAND_HEXES: tuple[str, ...] = (
    "#1d4ed8",
    "#38bdf8",
    "#60a5fa",
    "#06b6d4",
    "#a855f7",
    "#7fa0c4",
    "#d4af37",
)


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


def test_mooniex_brand_truth_tokens_applied_and_banned_neon_absent():
    """Enforce CMO verified MoonieX Brand-Truth tokens across UI, Flex, Rich Menu & previews."""
    for path in (DEMO_HTML, LIFF_CSS):
        text = path.read_text(encoding="utf-8").lower()
        for token in (
            "#0c1c2b",
            "#0a1622",
            "#112438",
            "rgba(205, 172, 101, 0.28)",
            "#cdac65",
            "#e6d0a3",
            "#766540",
            "prompt",
            "tabular-nums",
            "#22c55e",
            "#ef4444",
            "#f59e0b",
        ):
            assert token in text, f"{path.name} missing MoonieX Brand-Truth token {token}"

    themed_files = [
        DEMO_HTML,
        LIFF_CSS,
        PROTO_ROOT / "mx_ea_line" / "flex_messages.py",
        PROTO_ROOT / "sompong_launcher" / "launcher.py",
        PROTO_ROOT / "sompong_launcher" / "launcher_2500x843.svg",
        PROTO_ROOT / "stage_b_pilot" / "flex_mobile_launcher.json",
        PROTO_ROOT / "stage_b_pilot" / "generate_richmenu_pngs.py",
        PROTO_ROOT / "stage_b_pilot" / "richmenu_tab1_services_2500x1686.svg",
        PROTO_ROOT / "stage_b_pilot" / "richmenu_tab2_ea_2500x1686.svg",
        *(PROTO_ROOT / "fixtures" / "flex").glob("*.json"),
        *(PROTO_ROOT / "stage_b_pilot" / "validate_flex").glob("*.json"),
        *(PROTO_ROOT / "previews").glob("*.svg"),
    ]
    assert len(themed_files) >= 19
    for path in themed_files:
        text = path.read_text(encoding="utf-8").lower()
        for banned in BANNED_OFF_BRAND_HEXES:
            assert banned not in text, f"banned off-brand color {banned} found in {path.relative_to(PROTO_ROOT)}"
