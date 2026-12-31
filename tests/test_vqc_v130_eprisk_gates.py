"""Regression tests for VQC v1.3.0 deterministic Code Gates (CEO Q-20261230-0328-0c03).

Covers:
1. REAL_FOOTAGE_FULLBLEED_GATE (manifest contain/shrunk box BLOCK + MP4 pixel-border bar scan BLOCK).
2. TEXT_BOX_OVERFLOW_GATE ('เผลออัดล็อต' overflowing 150px pill BLOCK + pre-box max_base_chars + auto_fit_pill_box() dynamic expansion).
3. PRESENTER_WARDROBE_ROTATION_GATE (4 approved raw 4K master MD5 check, no lipsync-on-lipsync, consecutive preset repeat BLOCK).
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from tools import video_qc as vqc


def _rule_findings(receipt: dict, rule_id: str) -> list[dict]:
    return [f for f in receipt["findings"] if f["rule_id"] == rule_id or str(f["rule_id"]).startswith(rule_id + "@")]


def test_default_rules_version_is_1_3_2() -> None:
    ver, rules = vqc.load_rules_version()
    assert ver == "1.3.2"
    assert rules["REAL_FOOTAGE_FULLBLEED_GATE"]["enabled"] is True
    assert rules["TEXT_BOX_OVERFLOW_GATE"]["enabled"] is True
    assert rules["PRESENTER_WARDROBE_ROTATION_GATE"]["enabled"] is True
    assert rules["LIPSYNC_TEMPORAL_SYNC_GATE"]["enabled"] is True
    assert rules["UI_CALLOUT_CENTERING_GATE"]["enabled"] is True


def test_text_box_overflow_blocks_eprisk_pill_and_autofit_expands() -> None:
    # Reproduce exact EPRISK1PCTV3 [0:53.1] defect: "เผลออัดล็อต" crammed into a fixed 150px pill @ 34px
    receipt = vqc.evaluate_qc(
        channel="mypasakon",
        fmt="9x16",
        platform="tiktok",
        run_media_probes=False,
        spec={
            "pills": [
                {"id": "poll_opt_a", "text": "1% - 2%", "w": 150, "font_size_px": 28, "pad_x_px": 14},
                {"id": "poll_opt_b", "text": "เผลออัดล็อต", "w": 150, "font_size_px": 34},
            ],
        },
    )
    hits = _rule_findings(receipt, "TEXT_BOX_OVERFLOW_GATE")
    assert any(f["result"] == "BLOCK" and f["shot_or_layer"] == "poll_opt_b" for f in hits)

    # Pre-box max_base_chars counter also blocks before rendering
    receipt_char = vqc.evaluate_qc(
        channel="mypasakon",
        fmt="9x16",
        platform="tiktok",
        run_media_probes=False,
        spec={
            "text_boxes": [
                {"id": "tight_badge", "text": "เผลออัดล็อต", "max_base_chars": 6},
            ],
        },
    )
    hits_char = _rule_findings(receipt_char, "TEXT_BOX_OVERFLOW_GATE")
    assert any(f["result"] == "BLOCK" and f["method"] == "pre_box_base_char_count" for f in hits_char)

    # auto_fit_pill_box expands container width cleanly so the same text PASSES
    fitted = vqc.auto_fit_pill_box("เผลออัดล็อต", font_size_px=34, min_w_px=150, max_w_px=320, pad_x_px=20)
    assert fitted["fits"] is True
    assert fitted["box_w_px"] > 150
    receipt_ok = vqc.evaluate_qc(
        channel="mypasakon",
        fmt="9x16",
        platform="tiktok",
        run_media_probes=False,
        spec={
            "pills": [
                {
                    "id": "poll_opt_b",
                    "text": "เผลออัดล็อต",
                    "w": fitted["box_w_px"],
                    "font_size_px": fitted["font_size_px"],
                    "pad_x_px": 20,
                },
            ],
        },
    )
    hits_ok = _rule_findings(receipt_ok, "TEXT_BOX_OVERFLOW_GATE")
    assert len(hits_ok) == 1 and hits_ok[0]["result"] == "PASS"


def test_real_footage_fullbleed_manifest_gate_blocks_shrunk_mt5() -> None:
    # Reproduce shrunk [145, 290, 790, 1080] MT5 recording on 1080x1920 canvas
    bad = vqc.evaluate_qc(
        channel="mypasakon",
        fmt="9x16",
        platform="tiktok",
        run_media_probes=False,
        spec={
            "shots": [
                {"id": "mt5_hook", "kind": "mt5", "start_s": 0.0, "end_s": 5.8, "box": [145, 310, 790, 1270]},
                {"id": "mt5_a2", "kind": "real_footage", "start_s": 21.0, "end_s": 25.0, "fit": "contain"},
            ],
        },
    )
    fb_hits = _rule_findings(bad, "REAL_FOOTAGE_FULLBLEED_GATE")
    assert len([f for f in fb_hits if f["result"] == "BLOCK"]) == 2

    good = vqc.evaluate_qc(
        channel="mypasakon",
        fmt="9x16",
        platform="tiktok",
        run_media_probes=False,
        spec={
            "shots": [
                {"id": "mt5_hook", "kind": "mt5", "start_s": 0.0, "end_s": 5.8, "box": [0, 0, 1080, 1920], "fit": "cover"},
            ],
        },
    )
    fb_good = _rule_findings(good, "REAL_FOOTAGE_FULLBLEED_GATE")
    assert len(fb_good) == 1 and fb_good[0]["result"] == "PASS"


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg required for MP4 border scan")
def test_real_footage_mp4_border_scanner_catches_pillarbox(tmp_path: Path) -> None:
    # Build a synthetic 2.0s clip with bright textured center (x=180..900, y=300..1620) and black pillarbox bars
    clip = tmp_path / "pillarboxed.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=black:s=1080x1920:r=10:d=2.0",
            "-f", "lavfi", "-i", "testsrc2=s=720x1320:r=10:d=2.0",
            "-filter_complex", "[0:v][1:v]overlay=180:300",
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            str(clip),
        ],
        check=True,
    )
    spans = vqc.scan_video_non_fullbleed_bars(clip, sample_fps=2.0, min_flagged_span_s=1.0)
    assert len(spans) >= 1
    assert "pillarbox" in spans[0]["reason"]


def test_presenter_wardrobe_rotation_and_raw_4k_master_gate() -> None:
    # 1) Consecutive repeat of Preset 01 + non-raw lipsync-on-lipsync -> BLOCK both
    bad = vqc.evaluate_qc(
        channel="mypasakon",
        fmt="9x16",
        platform="tiktok",
        run_media_probes=False,
        spec={
            "presenter": {
                "preset_id": "01",
                "previous_episode_preset_id": "01",
                "raw_master_md5": "deadbeef000000000000000000000000",
                "from_raw_master": False,
            },
        },
    )
    wr_bad = [f for f in _rule_findings(bad, "PRESENTER_WARDROBE_ROTATION_GATE") if f["result"] == "BLOCK"]
    assert len(wr_bad) == 2

    # 2) Rotated to Preset 02 (Olive Overshirt) using verified silent 4K raw master MD5 -> PASS
    good = vqc.evaluate_qc(
        channel="mypasakon",
        fmt="9x16",
        platform="tiktok",
        run_media_probes=False,
        spec={
            "presenter": {
                "preset_id": "02",
                "previous_episode_preset_id": "01",
                "raw_master_md5": "4d541612c97e0683177f4b0efacf3965",
                "from_raw_master": True,
            },
        },
    )
    wr_good = _rule_findings(good, "PRESENTER_WARDROBE_ROTATION_GATE")
    assert len(wr_good) == 1 and wr_good[0]["result"] == "PASS"
