"""Tests for fallback single flat SomPong per-user launcher (strictly separate from 2-tab staging)."""

from __future__ import annotations

import struct
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

LAUNCHER_DIR = Path(__file__).resolve().parent.parent / "prototypes" / "mx-ea-line-01" / "sompong_launcher"
DEMO_HTML = Path(__file__).resolve().parent.parent / "prototypes" / "mx-ea-line-01" / "demo" / "index.html"
STAGE_B_DIR = Path(__file__).resolve().parent.parent / "prototypes" / "mx-ea-line-01" / "stage_b_pilot"

if str(LAUNCHER_DIR) not in sys.path:
    sys.path.insert(0, str(LAUNCHER_DIR))

from launcher import (  # noqa: E402
    FORBIDDEN_ENDPOINTS,
    HEIGHT,
    LINE_MAX_BYTES,
    WIDTH,
    build_flat_launcher_menu,
    build_flat_launcher_plan,
    find_thai_font,
    render_launcher_png,
    validate_https_demo_url,
)


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "   ",
        "http://demo.mooniex-lab.app/demo",
        "https://staging-demo.example.invalid/mx-ea-line-01/demo",
        "https://example.com/demo",
        "https://sub.example.org/demo",
        "https://localhost/demo",
        "https://127.0.0.1/demo",
        "https://internal-host/demo",
        "https://{{HOST}}/demo",
        "https://demo.mooniex-lab.app/<replace>",
        "https://your-domain.com/demo",
        "https://user:pass@demo.mooniex-lab.app/demo",
    ],
)
def test_url_validator_fails_closed_on_placeholders_and_insecure_urls(bad_url: str):
    with pytest.raises(ValueError):
        validate_https_demo_url(bad_url)
    with pytest.raises(ValueError):
        build_flat_launcher_menu(bad_url)


def test_flat_launcher_menu_has_one_uri_only_and_zero_aliases_or_postbacks():
    real_url = "https://demo.mooniex-lab.app/mx-ea-line-01/demo"
    assert validate_https_demo_url(real_url) == real_url

    spec = build_flat_launcher_menu(real_url)
    assert spec["size"] == {"width": WIDTH, "height": HEIGHT}
    assert len(spec["chatBarText"]) <= 14
    assert len(spec["areas"]) == 1
    area = spec["areas"][0]
    assert area["bounds"] == {"x": 0, "y": 0, "width": WIDTH, "height": HEIGHT}
    assert area["action"]["type"] == "uri"
    assert area["action"]["uri"] == real_url
    assert len(area["action"]["label"]) <= 20
    raw = str(spec)
    assert "richmenuswitch" not in raw
    assert "richMenuAliasId" not in raw
    assert "postback" not in raw
    assert "mxea.v1" not in raw

    # Staging 2-tab specs remain intact & separate
    assert (STAGE_B_DIR / "line_richmenu_tab1_services.json").exists()
    assert (STAGE_B_DIR / "line_richmenu_tab2_ea.json").exists()


def test_plan_rollback_and_zero_forbidden_endpoints():
    plan_prev = build_flat_launcher_plan(
        tester_user_id="U_CEO_PILOT_01",
        previous_menu_id="richmenu-prior-777",
        demo_https_url="https://demo.mooniex-lab.app/mx-ea-line-01/demo",
    )
    assert plan_prev.mode == "DRY_RUN_ONLY"
    assert plan_prev.rollback_steps[0]["method"] == "POST"
    assert plan_prev.rollback_steps[0]["endpoint"].endswith("/richmenu/richmenu-prior-777")

    plan_none = build_flat_launcher_plan(
        tester_user_id="U_CEO_PILOT_01",
        previous_menu_id=None,
        demo_https_url="https://demo.mooniex-lab.app/mx-ea-line-01/demo",
    )
    assert plan_none.rollback_steps[0]["method"] == "DELETE"
    assert plan_none.rollback_steps[0]["endpoint"] == "/v2/bot/user/U_CEO_PILOT_01/richmenu"

    all_eps = [s["endpoint"] for s in plan_prev.apply_steps + plan_prev.rollback_steps + plan_none.rollback_steps]
    for ep in all_eps:
        for bad in FORBIDDEN_ENDPOINTS:
            assert bad not in ep


def test_svg_and_thai_font_png_renderer(tmp_path: Path):
    ET.fromstring((LAUNCHER_DIR / "launcher_2500x843.svg").read_text(encoding="utf-8"))

    out_png = tmp_path / "launcher_2500x843.png"
    try:
        find_thai_font()
        has_font = True
    except RuntimeError:
        has_font = False

    if has_font:
        meta = render_launcher_png(out_png)
        data = out_png.read_bytes()
        assert data[:8] == b"\x89PNG\r\n\x1a\n"
        w, h = struct.unpack("!II", data[16:24])
        assert (w, h) == (WIDTH, HEIGHT)
        assert meta["bytes"] <= LINE_MAX_BYTES
        assert meta["has_visible_text_ink"] is True
    else:
        with pytest.raises(RuntimeError, match="No Thai font found"):
            render_launcher_png(out_png)


def test_no_raw_secrets_and_mobile_edge_to_edge_demo():
    for path in LAUNCHER_DIR.iterdir():
        if path.is_file():
            text = path.read_text(encoding="utf-8")
            assert "Bearer " not in text
            assert "CHANNEL_ACCESS_TOKEN" not in text
            assert "CHANNEL_SECRET" not in text
    html = DEMO_HTML.read_text(encoding="utf-8")
    assert "@media (max-width: 440px)" in html
    assert "100dvh" in html
