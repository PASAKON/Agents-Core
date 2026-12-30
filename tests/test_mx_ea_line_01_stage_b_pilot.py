"""Tests for MX-EA-LINE-01 Stage B / CEO Private Pilot dry-run package."""

from __future__ import annotations

import json
import struct
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

PILOT_DIR = Path(__file__).resolve().parent.parent / "prototypes" / "mx-ea-line-01" / "stage_b_pilot"
if str(PILOT_DIR) not in sys.path:
    sys.path.insert(0, str(PILOT_DIR))

from generate_richmenu_pngs import LINE_MAX_BYTES, build_tab1_services_png, build_tab2_ea_png  # noqa: E402
from pilot_operator import FORBIDDEN_ENDPOINTS, build_dry_run_plan, validate_line_richmenu_spec  # noqa: E402


def _png_size(data: bytes) -> tuple[int, int]:
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    w, h = struct.unpack("!II", data[16:24])
    return w, h


def test_line_richmenu_jsons_and_aliases_are_valid():
    tab1 = json.loads((PILOT_DIR / "line_richmenu_tab1_services.json").read_text(encoding="utf-8"))
    tab2 = json.loads((PILOT_DIR / "line_richmenu_tab2_ea.json").read_text(encoding="utf-8"))
    aliases = json.loads((PILOT_DIR / "line_richmenu_aliases.json").read_text(encoding="utf-8"))

    assert validate_line_richmenu_spec(tab1) == []
    assert validate_line_richmenu_spec(tab2) == []
    assert aliases["scope"] == "per_user_only"
    assert aliases["overridesChannelDefault"] is False

    # Native richmenuswitch tabs match declared aliases
    alias_ids = {a["richMenuAliasId"] for a in aliases["aliases"]}
    for spec in (tab1, tab2):
        switches = [a["action"] for a in spec["areas"] if a["action"]["type"] == "richmenuswitch"]
        assert len(switches) == 2
        assert {s["richMenuAliasId"] for s in switches} == alias_ids

    # Tab 2 holds exactly 6 buttons below the 2-tab switch bar
    assert len(tab2["areas"]) == 8
    ea_labels = [a["action"]["label"] for a in tab2["areas"][2:]]
    assert ea_labels == ["ภาพรวม", "บัญชีของฉัน", "สถานะ EA", "พักเปิดไม้ใหม่/ต่อ", "ความเสี่ยง", "ติดต่อแอดมิน"]

    # Visual SVGs parse cleanly
    for svg_name in ("richmenu_tab1_services_2500x1686.svg", "richmenu_tab2_ea_2500x1686.svg"):
        ET.fromstring((PILOT_DIR / svg_name).read_text(encoding="utf-8"))


def test_generated_pngs_match_line_2500x1686_and_1mb_limit():
    for builder in (build_tab1_services_png, build_tab2_ea_png):
        png = builder()
        assert len(png) <= LINE_MAX_BYTES
        assert _png_size(png) == (2500, 1686)


def test_flex_mobile_launcher_is_safe_and_isolated():
    raw = (PILOT_DIR / "flex_mobile_launcher.json").read_text(encoding="utf-8")
    flex = json.loads(raw)
    assert flex["type"] == "flex"
    assert flex["transport"] == "replyToken_only"
    assert flex["push_allowed"] is False
    assert 1 <= len(flex["altText"]) <= 400
    assert "DEMO" in flex["altText"]
    assert "****1234" in flex["altText"]
    assert "ห้ามส่งรหัสผ่าน MT5 ในแชท" in raw
    # Points strictly to isolated staging demo URI placeholder, never prod
    uri = flex["contents"]["footer"]["contents"][0]["action"]["uri"]
    assert uri.startswith("https://staging-demo.example.invalid/")
    assert "mooniex.com" not in raw


def test_dry_run_plan_and_rollback_preserve_previous_menu_with_zero_forbidden_calls():
    plan_prev = build_dry_run_plan(
        tester_user_id="U_PILOT_TESTER_01",
        previous_menu_id="richmenu-prev-999",
        demo_https_uri="https://staging-demo.example.invalid/mx-ea-line-01/demo",
    )
    assert plan_prev.mode == "DRY_RUN_ONLY"
    assert plan_prev.rollback_steps[0]["method"] == "POST"
    assert plan_prev.rollback_steps[0]["endpoint"].endswith("/richmenu/richmenu-prev-999")

    plan_none = build_dry_run_plan(
        tester_user_id="U_PILOT_TESTER_01",
        previous_menu_id=None,
        demo_https_uri="https://staging-demo.example.invalid/mx-ea-line-01/demo",
    )
    assert plan_none.rollback_steps[0]["method"] == "DELETE"
    assert plan_none.rollback_steps[0]["endpoint"] == "/v2/bot/user/U_PILOT_TESTER_01/richmenu"

    all_eps = [s["endpoint"] for s in plan_prev.apply_steps + plan_prev.rollback_steps + plan_none.rollback_steps]
    for ep in all_eps:
        for bad in FORBIDDEN_ENDPOINTS:
            assert bad not in ep

    with pytest.raises(ValueError, match="https://"):
        build_dry_run_plan(
            tester_user_id="U_PILOT_TESTER_01",
            previous_menu_id=None,
            demo_https_uri="http://insecure.example/demo",
        )


def test_no_raw_tokens_or_secrets_in_pilot_package():
    for path in PILOT_DIR.iterdir():
        if path.is_file():
            text = path.read_text(encoding="utf-8")
            assert "Bearer " not in text
            assert "CHANNEL_ACCESS_TOKEN" not in text
            assert "CHANNEL_SECRET" not in text
