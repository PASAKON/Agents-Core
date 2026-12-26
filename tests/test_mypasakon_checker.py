"""Unit tests for tools/video_check_common.py (empty/dip frames, end freeze, RedZone)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tools.video_check_common import check_redzone_box, detect_empty_and_dip_frames, detect_end_freeze


def test_detect_end_freeze_catches_fxtm_v16_tail():
    moving = [2.5, 1.9, 3.1, 2.2, 1.8]
    frozen = [0.05, 0.02, 0.0, 0.01, 0.04, 0.02]
    assert detect_end_freeze(moving + frozen) == 6
    assert detect_end_freeze(moving + [0.1, 0.1, 2.0, 0.1, 0.1]) == 0
    # Localized motion_canvas bar-chart growth on flat #191410 bg: whole-frame mean <0.3, but >=0.04% pixels move
    chart_diffs = [0.08] * 10
    chart_pcts = [0.0015] * 10
    assert detect_end_freeze(chart_diffs, changed_pcts=chart_pcts) == 0
    assert detect_end_freeze(chart_diffs, changed_pcts=[0.0001] * 10) == 10


def test_detect_empty_and_single_frame_dip():
    means = [120.0] * 15
    stds = [40.0] * 15
    means[10] = 10.0  # t=0.333s single dark dip
    stds[12] = 4.0    # t=0.4s flat empty frame
    flagged = detect_empty_and_dip_frames(means, stds, fps=30)
    assert 0.333 in flagged
    assert 0.4 in flagged


def test_redzone_blocks_img1_bottom_disclaimer_collision():
    brand = json.loads((ROOT / "config" / "channels" / "mypasakon" / "BRAND_LOCK.json").read_text(encoding="utf-8"))
    # Old bottom: 18px (~y=1865) collides bottom_block_y [1455, 1870]
    bad = check_redzone_box({"id": "footer_legal", "x": 180, "y": 1850, "w": 720, "h": 24}, brand["redzone"])
    assert any("bottom_block_y" in e for e in bad)
    # New locked y=1430 sits cleanly above bottom RedZone [1455, 1870]
    good = check_redzone_box({"id": "footer_legal", "x": 180, "y": 1430, "w": 650, "h": 20}, brand["redzone"])
    assert good == []
    # Right-rail violation inside y=940..1710
    rail_bad = check_redzone_box({"id": "cap", "x": 500, "y": 1320, "w": 420, "h": 50}, brand["redzone"])
    assert any("right_rail" in e for e in rail_bad)
