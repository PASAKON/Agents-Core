"""Offline tests for tools/capture_operator.py (no Playwright or ffmpeg needed)."""
from __future__ import annotations

from pathlib import Path

from PIL import Image
import pytest

from tools import capture_operator as co


def test_cursor_path_smooth_and_bounded():
    pts = co.cursor_path((0, 0), (100, 200), steps=20, arc_px=25.0)
    assert len(pts) == 20
    assert pts[0] == (0.0, 0.0)
    assert pts[-1] == (100.0, 200.0)
    # Monotonic in y along a gentle arc
    ys = [p[1] for p in pts]
    assert all(b >= a for a, b in zip(ys, ys[1:]))


def test_overlay_cursor_draws_on_copy():
    base = Image.new("RGB", (200, 200), (10, 10, 10))
    drawn = co.overlay_cursor_on_frame(base, 100, 100, clicked=True)
    assert drawn.size == (200, 200)
    assert base.getpixel((100, 100)) == (10, 10, 10)
    assert drawn.getpixel((100, 100)) != (10, 10, 10)


def test_build_ffmpeg_args_cfr_h264_both_formats(tmp_path):
    for fmt, (w, h) in (("vertical", (1080, 1920)), ("horizontal", (1920, 1080))):
        cmd = co.build_ffmpeg_args(
            tmp_path / "f_%04d.png", 15, tmp_path / f"{fmt}.mp4", width=w, height=h, out_fps=30
        )
        assert "-vsync" in cmd and cmd[cmd.index("-vsync") + 1] == "cfr"
        assert "-r" in cmd and cmd[cmd.index("-r") + 1] == "30"
        assert "-c:v" in cmd and cmd[cmd.index("-c:v") + 1] == "libx264"
        assert f"scale={w}:{h}" in cmd[cmd.index("-vf") + 1]
        assert f"pad={w}:{h}" in cmd[cmd.index("-vf") + 1]


def test_forbidden_actions_refused(tmp_path):
    for bad_step in (
        {"action": "click", "selector": "button#submit"},
        {"action": "click", "label": "Confirm KYC"},
        {"action": "click", "text": "Withdraw funds"},
        {"action": "fill_then_clear", "selector": "input[name=password]", "value": "x"},
        {"action": "post", "selector": "#x"},
    ):
        with pytest.raises(co.ActionRefused):
            co.check_step_allowed(bad_step)

    # Safe shots.yaml loads cleanly
    shots_file = tmp_path / "shots.yaml"
    shots_file.write_text(
        "formats: [vertical, horizontal]\n"
        "shots:\n"
        "  - id: demo-1\n"
        "    url: https://example.com/demo\n"
        "    steps:\n"
        "      - {action: move, to: [100, 120]}\n"
        "      - {action: fill_then_clear, selector: 'input.search', value: 'hello'}\n"
        "      - {action: wait, ms: 300}\n",
        encoding="utf-8",
    )
    shots = co.load_capture_shots(shots_file)
    assert len(shots) == 1
    assert shots[0].formats == ["vertical", "horizontal"]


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
