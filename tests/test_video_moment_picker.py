"""Offline unit tests for R1 tools/video_moment_picker.py."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import video_moment_picker as mp  # noqa: E402


def test_score_and_pick_peaks_detects_synthetic_changes():
    # 5 seconds @ 30fps, 96x192 gray, two sudden flashes/cuts at frame 30 (1.0s) and frame 105 (3.5s)
    frames = np.full((150, 192, 96), 20, dtype=np.uint8)
    frames[30:90] = 200
    frames[105:, 40:140, 20:80] = 40  # localized overlay entrance
    scores = mp.score_frame_changes(frames, fps=30)
    peaks = mp.pick_peaks(scores, gap=6)
    times = [p / 30.0 for p in peaks]
    rec = mp.evaluate_recall(times, [1.0, 3.5], tol_s=0.1001)
    assert rec["hits"] == 2 and rec["recall_pct"] == 100.0


def test_allocate_moments_gives_hook_priority_quota():
    scores = np.zeros(300, dtype=np.float32)
    scores[15] = 5.0    # 0.5s (hook)
    scores[45] = 4.0    # 1.5s (hook)
    scores[150] = 10.0  # 5.0s (body)
    scores[240] = 9.0   # 8.0s (body)
    peaks = [150, 240, 15, 45]
    out = mp.allocate_moments(peaks, scores, duration_s=10.0, fps=30, sfx_onsets=[1.52, 7.0], budget=3, hook_s=3.0, hook_quota_frac=0.5)
    assert len(out) == 3
    hook_hits = [m for m in out if m["in_hook"]]
    assert len(hook_hits) >= 2
    assert any(m["kind"] == "visual+sfx" and abs(m["t_s"] - 1.5) <= 0.1 for m in out)


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="ffmpeg required")
def test_run_picker_writes_moments_and_strips_on_synth_clip(tmp_path: Path):
    pytest.importorskip("cv2")
    clip = tmp_path / "m.mp4"
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-nostdin", "-y",
            "-f", "lavfi", "-i", "color=c=#111111:s=180x320:r=30:d=1.5",
            "-f", "lavfi", "-i", "color=c=#e0a020:s=180x320:r=30:d=1.5",
            "-f", "lavfi", "-i", "color=c=#2090e0:s=180x320:r=30:d=1.5",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=4.5",
            "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0[v]",
            "-map", "[v]", "-map", "3:a",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-threads", "1", str(clip),
        ],
        check=True,
    )
    key_c = tmp_path / "cuts.json"
    key_c.write_text(json.dumps({"cuts": [1.5, 3.0]}), encoding="utf-8")
    out = tmp_path / "out"
    res = mp.run_picker(clip, out, key_cuts=key_c, write_strips=True)
    assert res["recall"]["all"]["recall_pct"] == 100.0
    assert (out / "moments.json").is_file()
    assert (out / "hook_strip.jpg").is_file()
    assert (out / "moment_strips.jpg").is_file()
