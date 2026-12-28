"""Pure-Python unit tests for tools/video_defect_ledger.py (zero cv2 dependency)."""
from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import video_defect_ledger as vdl  # noqa: E402


def _write_cmp(path: Path, *, sim: float = 89.77, cut_pct: float = 38.24, edge: float = 0.145) -> Path:
    path.write_text(
        json.dumps({
            "quality_gate": {
                "visual_similarity_pct": sim,
                "cut_match_pct": cut_pct,
                "edge_corr": edge,
            }
        }),
        encoding="utf-8",
    )
    return path


def test_defect_codes_match_exact_10_code_cgo_enum():
    assert vdl.DEFECT_CODES == (
        "MISS_CUT",
        "FROZEN_FRAME",
        "TEXT_POS_OVERLAP",
        "FONT_STYLE_COLOR",
        "BG_LAYER_MISSING",
        "TIMING_SYNC",
        "MOTION_EASING",
        "SAFE_ZONE_CROP",
        "AUDIO_LUFS_SFX",
        "OTHER",
    )


def test_log_validation_refuses_bad_inputs(tmp_path: Path):
    ledger = tmp_path / "defects.jsonl"
    cj = _write_cmp(tmp_path / "compare.json")

    with pytest.raises(ValueError, match="round"):
        vdl.log_defect(
            ledger_path=ledger, clip_id="S1", channel="black_liquidity", round_num=4,
            defect_code="MISS_CUT", shot_id="S03", t_start_s=2.0, t_end_s=2.5,
            compare_json=cj, measured_evidence="cut delayed by +4f vs orig",
            fix_applied="shifted cut to t=2.00s in timeline",
        )
    with pytest.raises(ValueError, match="unknown defect_code"):
        vdl.log_defect(
            ledger_path=ledger, clip_id="S1", channel="black_liquidity", round_num=1,
            defect_code="BAD_CODE", shot_id="S03", t_start_s=2.0, t_end_s=2.5,
            compare_json=cj, measured_evidence="cut delayed by +4f vs orig",
            fix_applied="shifted cut to t=2.00s in timeline",
        )
    with pytest.raises(ValueError, match="not found"):
        vdl.log_defect(
            ledger_path=ledger, clip_id="S1", channel="black_liquidity", round_num=1,
            defect_code="MISS_CUT", shot_id="S03", t_start_s=2.0, t_end_s=2.5,
            compare_json=tmp_path / "missing.json", measured_evidence="cut delayed by +4f vs orig",
            fix_applied="shifted cut to t=2.00s in timeline",
        )
    with pytest.raises(ValueError, match="measured_evidence"):
        vdl.log_defect(
            ledger_path=ledger, clip_id="S1", channel="black_liquidity", round_num=1,
            defect_code="MISS_CUT", shot_id="S03", t_start_s=2.0, t_end_s=2.5,
            compare_json=cj, measured_evidence="bad",
            fix_applied="shifted cut to t=2.00s in timeline",
        )
    with pytest.raises(ValueError, match="fix_applied"):
        vdl.log_defect(
            ledger_path=ledger, clip_id="S1", channel="black_liquidity", round_num=1,
            defect_code="MISS_CUT", shot_id="S03", t_start_s=2.0, t_end_s=2.5,
            compare_json=cj, measured_evidence="cut delayed by +4f vs orig",
            fix_applied="fixed",
        )
    assert not ledger.exists()


def test_log_and_summary_adr_0026_readiness(tmp_path: Path):
    ledger = tmp_path / "defects.jsonl"
    cj = _write_cmp(tmp_path / "compare.json")

    r1 = vdl.log_defect(
        ledger_path=ledger, clip_id="S1", channel="black_liquidity", round_num=1,
        defect_code="MISS_CUT", shot_id="S03", t_start_s=4.2, t_end_s=4.6,
        compare_json=cj, measured_evidence="13/34 cuts matched; S03 late by +5 frames",
        fix_applied="snapped S03 cut timestamp to F126 in timeline",
        skill_name="CMO_Procedure_BlackLiquidity_Cut",
        skill_rule_candidate="always align cut to audio transient",
    )
    assert r1["metrics"] == {"visual_similarity_pct": 89.77, "cut_match_pct": 38.24, "edge_corr": 0.145}

    # Same clip second occurrence -> NOT adr_0026_ready yet (distinct_clips=1)
    vdl.log_defect(
        ledger_path=ledger, clip_id="S1", channel="black_liquidity", round_num=2,
        defect_code="MISS_CUT", shot_id="S09", t_start_s=12.0, t_end_s=12.4,
        compare_json=cj, measured_evidence="S09 flash cut skipped at 12.1s",
        fix_applied="inserted 3-frame white flash cut at 12.1s",
    )
    s1 = vdl.summarize_ledger(ledger)
    assert s1[0]["total_occurrences"] == 2 and s1[0]["distinct_clips"] == 1 and s1[0]["adr_0026_ready"] is False

    # Second distinct clip -> adr_0026_ready = True!
    vdl.log_defect(
        ledger_path=ledger, clip_id="S2", channel="black_liquidity", round_num=1,
        defect_code="MISS_CUT", shot_id="S02", t_start_s=1.8, t_end_s=2.1,
        compare_json=cj, measured_evidence="S02 cut missed by +6 frames in round 1",
        fix_applied="moved S02 transition back 6 frames",
    )
    vdl.log_defect(
        ledger_path=ledger, clip_id="S1", channel="black_liquidity", round_num=1,
        defect_code="TEXT_POS_OVERLAP", shot_id="S05", t_start_s=7.0, t_end_s=8.5,
        compare_json=cj, measured_evidence="lower-third box overlapped caption band by 28px",
        fix_applied="raised caption band y from 1420px to 1360px",
    )

    summary = vdl.summarize_ledger(ledger)
    miss = next(r for r in summary if r["defect_code"] == "MISS_CUT")
    txt = next(r for r in summary if r["defect_code"] == "TEXT_POS_OVERLAP")
    assert miss["distinct_clips"] == 2 and miss["total_occurrences"] == 3 and miss["adr_0026_ready"] is True
    assert txt["distinct_clips"] == 1 and txt["adr_0026_ready"] is False

    md = vdl.format_summary_md(summary)
    assert "| `black_liquidity` | `MISS_CUT` | `3` | `2` | `YES` |" in md
    assert vdl._cli(["summary", "--ledger", str(ledger), "--format", "json"]) == 0
