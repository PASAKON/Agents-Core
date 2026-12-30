"""Unit tests for VQC v1.3.1 LIPSYNC_TEMPORAL_SYNC_GATE (CEO Q-20261230-0905-da51)."""
from __future__ import annotations

import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import video_qc as vqc


def _rule_findings(receipt: dict, rule_id: str) -> list[dict]:
    return [f for f in receipt["findings"] if f["rule_id"] == rule_id or str(f["rule_id"]).startswith(rule_id + "@")]


def _run_v131(tmp_path: Path, timeline: dict, *, spec: dict | None = None) -> dict:
    tl_path = tmp_path / "timeline.json"
    tl_path.write_text(json.dumps(timeline, ensure_ascii=False), encoding="utf-8")
    return vqc.evaluate_qc(
        channel="mypasakon",
        fmt="9x16",
        platform="tiktok",
        rules_version="1.3.1",
        spec=spec or {"on_screen_texts": ["เทรดทองแม่น 70% ทำไมพอร์ตไม่โต"]},
        timeline_path=tl_path,
        run_media_probes=False,
    )


def test_blocks_24fps_lipsync_on_30fps_timeline_without_resample(tmp_path: Path):
    receipt = _run_v131(tmp_path, {
        "fps": 30,
        "on_screen_texts": ["เทรดทองแม่น 70% ทำไมพอร์ตไม่โต"],
        "lipsync_slots": [{
            "id": "hook_00_0595",
            "start_s": 0.0,
            "end_s": 5.95,
            "raw_fps": 24.0,
            "source_frames": 143,
            "raw_duration_s": 5.958,
            "resampled_to_timeline_fps": False,
        }],
    })
    blocked = [f for f in _rule_findings(receipt, "LIPSYNC_TEMPORAL_SYNC_GATE") if f["result"] == "BLOCK"]
    assert len(blocked) >= 2
    assert receipt["overall_status"] == "BLOCK"


def test_blocks_modulo_wrap_and_duration_drift(tmp_path: Path):
    receipt = _run_v131(tmp_path, {
        "fps": 30,
        "on_screen_texts": ["เทรดทองแม่น 70% ทำไมพอร์ตไม่โต"],
        "lipsync_slots": [{
            "id": "hook_wrap",
            "start_s": 0.0,
            "end_s": 5.95,
            "raw_fps": 30.0,
            "source_frames": 179,
            "raw_duration_s": 4.80,
            "resampled_to_timeline_fps": True,
            "modulo_wrap": True,
        }],
    })
    blocked = [f for f in _rule_findings(receipt, "LIPSYNC_TEMPORAL_SYNC_GATE") if f["result"] == "BLOCK"]
    assert len(blocked) == 2
    assert receipt["overall_status"] == "BLOCK"


def test_passes_properly_resampled_30fps_cfr_lipsync_slot(tmp_path: Path):
    receipt = _run_v131(tmp_path, {
        "fps": 30,
        "on_screen_texts": ["เทรดทองแม่น 70% ทำไมพอร์ตไม่โต"],
        "lipsync_slots": [{
            "id": "hook_00_0595",
            "start_s": 0.0,
            "end_s": 5.95,
            "raw_fps": 24.0,
            "source_frames": 179,
            "raw_duration_s": 5.958,
            "resampled_to_timeline_fps": True,
            "modulo_wrap": False,
        }],
    })
    ls = _rule_findings(receipt, "LIPSYNC_TEMPORAL_SYNC_GATE")
    assert len(ls) == 1
    assert ls[0]["result"] == "PASS"
    assert receipt["overall_status"] == "PASS"
