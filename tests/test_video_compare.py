"""Offline unit tests for R2 tools/video_compare.py (3 planted synthetic errors)."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import video_compare as vc  # noqa: E402


def _make_video(
    path: Path,
    *,
    cut_s: float = 2.0,
    lower_box_x: int = 20,
    with_audio_burst: bool = True,
) -> None:
    """Create a 4.0s 30fps 180x320 clip with a hard cut, a white box in lower third, and an audio burst at 1-2s."""
    audio_expr = (
        "volume=enable='between(t,1.0,1.9)':volume=1.0:eval=frame,volume=enable='not(between(t,1.0,1.9))':volume=0.0:eval=frame"
        if with_audio_burst
        else "volume=0.0"
    )
    vf = (
        f"[0:v][1:v]concat=n=2:v=1:a=0,"
        f"drawbox=x={lower_box_x}:y=245:w=70:h=45:color=white:t=fill[v]"
    )
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-nostdin", "-y",
            "-f", "lavfi", "-i", f"color=c=#102030:s=180x320:r=30:d={cut_s:.4f}",
            "-f", "lavfi", "-i", f"color=c=#c8b020:s=180x320:r=30:d={4.0 - cut_s:.4f}",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=4.0",
            "-filter_complex", vf,
            "-af", audio_expr,
            "-map", "[v]", "-map", "2:a",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-threads", "1", str(path),
        ],
        check=True,
    )


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="ffmpeg required")
def test_video_compare_catches_all_three_planted_errors(tmp_path: Path):
    pytest.importorskip("cv2")
    orig = tmp_path / "orig.mp4"
    reb = tmp_path / "rebuild.mp4"
    # Planted errors:
    # 1. Cut is 3 frames late (2.00s -> 2.10s @ 30fps)
    # 2. White box in lower third shifted right (x=20 -> x=90)
    # 3. Missing audio burst at 1.0-1.9s
    _make_video(orig, cut_s=2.0, lower_box_x=20, with_audio_burst=True)
    _make_video(reb, cut_s=2.1, lower_box_x=90, with_audio_burst=False)

    out = tmp_path / "cmp"
    rep = vc.compare_videos(orig, reb, out, sample_fps=10.0, strip_fps=5.0, max_worst=5, write_sheets=True)

    # 1. Cut timing error caught (~+3 frames)
    ca = rep["cut_alignment"]
    assert ca["matched_count"] == 1
    assert 2.0 <= ca["median_offset_frames"] <= 4.0

    # 2. Lower-third shifted box localized cleanly
    bands = rep["visual_diff"]["band_similarity_pct"]
    assert bands["lower"] < bands["upper"]
    assert bands["lower"] < bands["middle"]
    assert any(w["dominant_band"] in ("lower", "middle") for w in rep["visual_diff"]["worst_moments"])

    # 3. Missing audio burst caught at t=1s
    missing = rep["audio_diff"]["missing_bursts"]
    assert missing and any(b["t_s"] == 1 for b in missing)

    # Outputs & sheets exist
    assert (out / "compare.json").is_file()
    assert (out / "COMPARE-REPORT.md").is_file()
    assert (out / "sheets" / "side_by_side_overview.jpg").is_file()
    assert (out / "sheets" / "worst_moments_strips.jpg").is_file()
    loaded = json.loads((out / "compare.json").read_text(encoding="utf-8"))
    assert loaded["schema_version"] == "r2.compare.v1"


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="ffmpeg required")
def test_video_compare_identical_clip_scores_near_100(tmp_path: Path):
    pytest.importorskip("cv2")
    orig = tmp_path / "same.mp4"
    _make_video(orig, cut_s=2.0, lower_box_x=20, with_audio_burst=True)
    rep = vc.compare_videos(orig, orig, tmp_path / "same_out", sample_fps=5.0, write_sheets=False)
    assert rep["visual_diff"]["overall_similarity_pct"] >= 99.9
    assert rep["cut_alignment"]["median_offset_frames"] == 0.0
    assert rep["audio_diff"]["missing_bursts"] == []


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="ffmpeg required")
def test_stream_pair_metrics_uses_float32_and_detects_cuts(tmp_path: Path):
    orig = tmp_path / "s_orig.mp4"
    reb = tmp_path / "s_reb.mp4"
    _make_video(orig, cut_s=2.0, lower_box_x=20, with_audio_burst=False)
    _make_video(reb, cut_s=2.1, lower_box_x=20, with_audio_burst=False)
    samples, oc, rc = vc._stream_pair_metrics(orig, reb, stream_fps=30.0, sample_fps=10.0, chunk_frames=32)
    assert len(samples) >= 35
    assert len(oc) == 1 and 1.9 <= oc[0] <= 2.1
    assert len(rc) == 1 and 2.0 <= rc[0] <= 2.2
    assert vc._safe_pearson(
        __import__("numpy").array([1, 2, 3], dtype=__import__("numpy").uint8),
        __import__("numpy").array([2, 4, 6], dtype=__import__("numpy").uint8),
    ) > 0.999
