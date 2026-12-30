"""Offline tests for tools/capture_operator.py (no Playwright or ffmpeg needed)."""
from __future__ import annotations

import json
from pathlib import Path

from PIL import Image
import pytest

from tools import bl_realfootage as br
from tools import capture_operator as co


def test_cursor_path_smooth_and_bounded():
    pts = co.cursor_path((0, 0), (100, 200), steps=20, arc_px=25.0)
    assert len(pts) == 20
    assert pts[0] == (0.0, 0.0)
    assert pts[-1] == (100.0, 200.0)
    ys = [p[1] for p in pts]
    assert all(b >= a for a, b in zip(ys, ys[1:]))


def test_overlay_cursor_draws_on_copy():
    base = Image.new("RGB", (200, 200), (10, 10, 10))
    drawn = co.overlay_cursor_on_frame(base, 100, 100, clicked=True)
    assert drawn.size == (200, 200)
    assert base.getpixel((100, 100)) == (10, 10, 10)
    assert drawn.getpixel((100, 100)) != (10, 10, 10)


def test_viewports_and_cursor_scaling():
    assert co.VIEWPORTS["vertical"]["css"] == (360, 640)
    assert co.VIEWPORTS["vertical"]["device_scale_factor"] == 3
    assert co.VIEWPORTS["horizontal"]["css"] == (1280, 720)
    assert co.VIEWPORTS["horizontal"]["device_scale_factor"] == 1.5
    assert co.css_to_image_pos(180, 320, (360, 640), (1080, 1920)) == (540.0, 960.0)
    assert co.css_to_image_pos(640, 360, (1280, 720), (1920, 1080)) == (960.0, 540.0)


def test_build_ffmpeg_args_cfr_h264_both_formats(tmp_path):
    for fmt, (w, h) in (("vertical", (1080, 1920)), ("horizontal", (1920, 1080))):
        cmd = co.build_ffmpeg_args(
            tmp_path / "f_%04d.png", 15, tmp_path / f"{fmt}.mp4", width=w, height=h, out_fps=30
        )
        assert "-fps_mode" in cmd and cmd[cmd.index("-fps_mode") + 1] == "cfr"
        assert "-r" in cmd and cmd[cmd.index("-r") + 1] == "30"
        assert "-c:v" in cmd and cmd[cmd.index("-c:v") + 1] == "libx264"
        assert f"scale={w}:{h}" in cmd[cmd.index("-vf") + 1]
        assert f"pad={w}:{h}" in cmd[cmd.index("-vf") + 1]


def test_forbidden_actions_and_normalization_refused(tmp_path):
    for bad_step in (
        {"action": "click", "selector": "button#submit"},
        {"action": "click", "selector": "#btn_submit"},
        {"action": "click", "selector": ".submitBtn"},
        {"action": "click", "label": "Confirm KYC"},
        {"action": "click", "text": "Withdraw funds"},
        {"action": "click", "text": "ยืนยัน"},
        {"action": "click", "text": "สมัครสมาชิก"},
        {"action": "click", "text": "ฝากเงิน"},
        {"action": "click", "text": "ถอนเงิน"},
        {"action": "click", "text": "ส่งข้อมูล"},
        {"action": "click", "text": "บันทึก"},
        {"action": "click", "text": "ชำระเงิน"},
        {"action": "fill_then_clear", "selector": "input[name=password]", "value": "x"},
        {"action": "post", "selector": "#x"},
    ):
        with pytest.raises(co.ActionRefused):
            co.check_step_allowed(bad_step)

    shots_file = tmp_path / "shots.yaml"
    shots_file.write_text(
        "formats: [vertical, horizontal]\n"
        "shots:\n"
        "  - id: demo-1\n"
        "    url: https://example.com/demo?token=secret123\n"
        "    steps:\n"
        "      - {action: move, to: [100, 120]}\n"
        "      - {action: fill_then_clear, selector: 'input.search', value: 'my_demo_val'}\n"
        "      - {action: wait, ms: 300}\n",
        encoding="utf-8",
    )
    shots = co.load_capture_shots(shots_file)
    assert len(shots) == 1
    assert shots[0].formats == ["vertical", "horizontal"]


def test_live_element_guard_refuses_hidden_submit_and_sensitive_fields():
    # Unreadable element fails closed
    with pytest.raises(co.ActionRefused):
        co.check_live_element_allowed("click", None)
    # Generic selector hiding real submit / Thai label
    with pytest.raises(co.ActionRefused):
        co.check_live_element_allowed("click", {"tag": "button", "type": "submit", "text": "Go"})
    with pytest.raises(co.ActionRefused):
        co.check_live_element_allowed("click", {"tag": "button", "type": "button", "text": "ยืนยัน"})
    with pytest.raises(co.ActionRefused):
        co.check_live_element_allowed("click", {"tag": "a", "aria_label": "withdrawNow"})
    with pytest.raises(co.ActionRefused):
        co.check_live_element_allowed("click", {"tag": "button", "form_text": "payment form"})
    # Sensitive fills
    with pytest.raises(co.ActionRefused):
        co.check_live_element_allowed("fill_then_clear", {"tag": "input", "type": "password"})
    with pytest.raises(co.ActionRefused):
        co.check_live_element_allowed("fill_then_clear", {"tag": "input", "autocomplete": "one-time-code"})
    with pytest.raises(co.ActionRefused):
        co.check_live_element_allowed("fill_then_clear", {"tag": "input", "autocomplete": "cc-number"})
    # Input type=image and label wrapping submit control
    with pytest.raises(co.ActionRefused):
        co.check_live_element_allowed("click", {"tag": "input", "type": "image"})
    with pytest.raises(co.ActionRefused):
        co.check_live_element_allowed(
            "click",
            {"tag": "label", "text": "Go", "control": {"tag": "button", "type": "submit", "text": "Go"}},
        )
    # Benign search input passes
    co.check_live_element_allowed(
        "fill_then_clear",
        {"tag": "input", "type": "search", "name": "q", "aria_label": "Search docs", "form_text": "Search"},
    )


def test_live_element_js_real_chromium():
    pw_mod = pytest.importorskip("playwright.sync_api")
    with pw_mod.sync_playwright() as pw:
        browser = None
        for kwargs in ({}, {"channel": "chromium"}):  # headless shell, else the full build
            try:
                browser = pw.chromium.launch(headless=True, **kwargs)
                break
            except Exception as exc:  # noqa: BLE001
                why = str(exc).splitlines()[0]
        if browser is None:
            pytest.skip(f"Chromium unavailable: {why}")
        try:
            page = browser.new_page()
            page.set_content(
                '<form id="f">'
                '<button type="submit" id="b1"><span>Go</span></button>'
                '<button id="b2">Next</button>'
                '<input type="image" id="img1" alt="ok">'
                '<label for="b1" id="lbl1"><span>Click me</span></label>'
                '<button type="submit"><span onclick="void 0" id="nested">Go</span></button>'
                '<label for="b1"><span onclick="void 0" id="nestedlbl">Go</span></label>'
                '</form>'
                '<a href="/docs" id="lnk">Read docs</a>'
            )
            for sel in ("#b1 span", "#b2", "#img1", "#lbl1 span", "#nested", "#nestedlbl"):
                info = page.locator(sel).evaluate(co.LIVE_ELEMENT_JS)
                with pytest.raises(co.ActionRefused):
                    co.check_live_element_allowed("click", info)
            lnk_info = page.locator("#lnk").evaluate(co.LIVE_ELEMENT_JS)
            co.check_live_element_allowed("click", lnk_info)
        finally:
            browser.close()


def test_censor_boxes_fail_closed():
    rule = br.CensorRule(label="account_badge", selector=".acct")
    shot = br.Shot(id="s1", url="https://example.com", covers=[], censor=[rule])
    helper = object()
    # Target not ok -> raises CensorTargetMissing
    with pytest.raises(co.CensorTargetMissing, match="censor_target_missing:account_badge"):
        co.resolve_censor_boxes_strict(
            helper,
            {"scrollX": 0, "scrollY": 0, "dpr": 1, "targets": [{"ok": False, "boxes": []}]},
            shot, 1080, 1920,
        )
    # Target ok with empty boxes -> still raises
    with pytest.raises(co.CensorTargetMissing, match="censor_target_missing:account_badge"):
        co.resolve_censor_boxes_strict(
            helper,
            {"scrollX": 0, "scrollY": 0, "dpr": 1, "targets": [{"ok": True, "boxes": []}]},
            shot, 1080, 1920,
        )
    # Valid box succeeds
    boxes = co.resolve_censor_boxes_strict(
        helper,
        {"scrollX": 0, "scrollY": 0, "dpr": 1,
         "targets": [{"ok": True, "boxes": [{"x": 10, "y": 20, "width": 100, "height": 40}]}]},
        shot, 1080, 1920,
    )
    assert len(boxes) == 1


def test_wait_and_duration_frame_counts():
    assert co.frames_for_ms(500, 15) == 8
    assert co.frames_for_ms(600, 15) == 9
    assert co.frames_for_ms(1000, 15) == 15
    assert co.frames_to_pad_duration(10, 3.0, 15) == 35
    assert co.frames_to_pad_duration(50, 3.0, 15) == 0


def test_contact_keyframes_include_events_and_min_six():
    idx = co.select_contact_keyframes(45, event_frames=[12, 27, 33], min_frames=6)
    assert len(idx) >= 6
    assert 0 in idx and 44 in idx
    assert {12, 27, 33}.issubset(set(idx))
    assert idx == sorted(set(idx))


def test_manifest_and_dry_run_strip_value_and_query(tmp_path, capsys):
    shots_file = tmp_path / "shots.yaml"
    shots_file.write_text(
        "shots:\n"
        "  - id: s1\n"
        "    url: https://example.com/page?api_key=TOPSECRET&foo=bar#frag\n"
        "    steps:\n"
        "      - {action: fill_then_clear, selector: 'input.q', value: 'ULTRA_PRIVATE'}\n",
        encoding="utf-8",
    )
    shots = co.load_capture_shots(shots_file)
    entry = co.build_manifest_entry(
        shots[0], "vertical", tmp_path / "s1.mp4", [tmp_path / "kf_0.png"], frame_count=45, in_fps=15
    )
    dumped = json.dumps(entry)
    assert "TOPSECRET" not in dumped
    assert "foo=bar" not in dumped
    assert "ULTRA_PRIVATE" not in dumped
    assert entry["url"] == "https://example.com/page"

    rc = co.main(["run", "--shots", str(shots_file), "--out", str(tmp_path / "out"), "--dry-run"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "TOPSECRET" not in out
    assert "ULTRA_PRIVATE" not in out
    assert "https://example.com/page" in out


def test_build_contact_sheet(tmp_path):
    paths = []
    for i, color in enumerate(((255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0))):
        p = tmp_path / f"k{i}.png"
        Image.new("RGB", (640, 360), color).save(p)
        paths.append(p)
    out = co.build_contact_sheet(paths, tmp_path / "sheet.png", cols=2, thumb_size=(160, 160))
    assert out.is_file()
    with Image.open(out) as im:
        assert im.size == (2 * 160 + 3 * 12, 2 * 160 + 3 * 12)


def test_launch_browser_uses_installed_chrome_only_when_chromium_is_missing(monkeypatch):
    import os
    import sys
    from types import SimpleNamespace

    calls = []
    monkeypatch.setattr(sys, "platform", "darwin")

    def launch(error, fail_channels=()):
        def _launch(**kw):
            calls.append(kw)
            ch = kw.get("channel")
            if ch is None or ch in fail_channels:
                raise RuntimeError(error)
            return ch
        return SimpleNamespace(chromium=SimpleNamespace(launch=_launch))

    assert co.launch_browser(launch("Executable doesn't exist at /x", fail_channels=("chromium",))) == "chrome"
    assert calls == [
        {"headless": True},
        {"headless": True, "channel": "chromium"},
        {"headless": True, "channel": "chrome"},
    ]
    calls.clear()
    assert co.launch_browser(launch("Executable doesn't exist at /x")) == "chromium"
    assert calls == [{"headless": True}, {"headless": True, "channel": "chromium"}]
    with pytest.raises(RuntimeError, match="crashed"):
        co.launch_browser(launch("crashed"))


def test_launch_browser_linux_strips_dbus_and_passes_disable_dbus(monkeypatch):
    import sys
    from types import SimpleNamespace

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/run/user/0/dead")
    monkeypatch.setenv("KEEP_TEST_ENV", "1")
    seen = []

    def _launch(**kw):
        seen.append(kw)
        return "browser"

    pw = SimpleNamespace(chromium=SimpleNamespace(launch=_launch))
    assert co.launch_browser(pw) == "browser"
    assert len(seen) == 1
    assert seen[0]["headless"] is True
    assert "--disable-dbus" in seen[0]["args"]
    assert "DBUS_SESSION_BUS_ADDRESS" not in seen[0]["env"]
    assert seen[0]["env"]["KEEP_TEST_ENV"] == "1"
