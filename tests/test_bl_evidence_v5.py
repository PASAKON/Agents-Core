from __future__ import annotations

import numpy as np
import pytest

pytest.importorskip("cv2", reason="cv2 is not installed in CI")

from tools.bl_evidence_v5 import (
    CAMERA_MODES,
    ShotSpec,
    apply_human_camera,
    dom_line_rects_js,
    frameless_transparent_bug_css,
    paint_dom_line_highlights,
    render_full_9x16_page,
    validate_ep_shot_plan,
    wrap_16x9_with_reflection,
)


def test_valid_ep69_v5_shot_plan_passes() -> None:
    plan = [
        ShotSpec("01", "q1_google_lab.mp4", "16:9", "STILL", is_moving_video=True, use_reflection=True),
        ShotSpec("02", "btc_chart", "16:9", "PAN_HOLD", use_reflection=True),
        ShotSpec("03", "secp256k1_c", "9:16", "PUNCH_HOLD"),
        ShotSpec("04", "bips_table", "9:16", "SCROLL"),
        ShotSpec("05", "anthropic_statement", "9:16", "STEP_HOLD"),
        ShotSpec("06", "ibm_system_two.mp4", "16:9", "STILL", is_moving_video=True, use_reflection=True),
        ShotSpec("07", "nist_pqc", "9:16", "STILL"),
        ShotSpec("08", "bitcoin_cpp", "9:16", "ZOOM_OUT"),
        ShotSpec("09", "bip360_draft", "9:16", "PUNCH_HOLD"),
        ShotSpec("10", "willow_chip.mp4", "16:9", "STILL", is_moving_video=True, use_reflection=True),
    ]
    ok, errors = validate_ep_shot_plan(plan)
    assert ok, errors


def test_rejects_duplicate_footage_in_second_spot() -> None:
    plan = [
        ShotSpec("01", "q1.mp4", "16:9", "STILL", is_moving_video=True, use_reflection=True),
        ShotSpec("02", "anthropic_statement", "9:16", "STILL"),
        ShotSpec("03", "nist_pqc", "9:16", "PUNCH_HOLD"),
        ShotSpec("04", "anthropic_statement", "9:16", "STEP_HOLD"),  # reused in 2nd spot -> forbidden!
    ]
    ok, errors = validate_ep_shot_plan(plan)
    assert not ok
    assert any("Duplicate footage asset" in e for e in errors)


def test_rejects_consecutive_identical_camera_modes_and_9x16_reflection() -> None:
    plan = [
        ShotSpec("01", "q1.mp4", "16:9", "STILL", is_moving_video=True, use_reflection=True),
        ShotSpec("02", "doc_a", "9:16", "SCROLL", use_reflection=True),
        ShotSpec("03", "doc_b", "9:16", "SCROLL"),
    ]
    ok, errors = validate_ep_shot_plan(plan)
    assert not ok
    assert any("Consecutive identical camera_mode" in e for e in errors)
    assert any("9:16 full-screen but sets use_reflection=True" in e for e in errors)


def test_dom_highlights_and_compositors_preserve_geometry() -> None:
    assert "background: transparent !important" in frameless_transparent_bug_css()
    assert "getClientRects" in dom_line_rects_js()

    page = np.full((1920, 1080, 3), 245, dtype=np.uint8)
    rects = [[32, 723, 1037, 767], [32, 824, 558, 868]]
    highlighted = paint_dom_line_highlights(page, rects, progress=1.0)
    # Highlighted line 2 stops around x=558+4, leaving x=750 untouched white (245)
    assert int(highlighted[845, 200, 0]) < 245
    assert int(highlighted[845, 750, 0]) == 245

    full_9x16 = render_full_9x16_page(highlighted, is_light=True)
    assert full_9x16.shape == (1920, 1080, 3)

    band_16x9 = np.full((620, 1080, 3), 80, dtype=np.uint8)
    reflected = wrap_16x9_with_reflection(band_16x9, is_light=False)
    assert reflected.shape == (1920, 1080, 3)

    tall = np.full((2300, 1220, 3), 60, dtype=np.uint8)
    for mode in CAMERA_MODES:
        frm = apply_human_camera(tall, mode, f_rel=10, dur_frames=60)
        assert frm.shape == (1920, 1080, 3)
