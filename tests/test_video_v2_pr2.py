"""VIDEO-283133 V2 PR 2 synthetic tests: slow zoom (must not read static), pan/rotate,
layer entrance/exit window, text entrance/exit, and NumPy SFX onset detection.

Zero media files in git; all fixtures generated inside `tmp_path` (ffmpeg -threads 1, 0 USD).
"""
from __future__ import annotations

import shutil
import subprocess
import wave
from pathlib import Path

import numpy as np
import pytest

from tools import video_motion as vm


def _make_textured_card(w: int = 360, h: int = 240, seed: int = 19) -> np.ndarray:
    cv2 = pytest.importorskip("cv2")
    rng = np.random.default_rng(seed)
    img = np.full((h, w, 3), (20, 24, 30), dtype=np.uint8)
    for _ in range(55):
        x0, y0 = int(rng.integers(10, w - 45)), int(rng.integers(10, h - 45))
        x1, y1 = x0 + int(rng.integers(16, 40)), y0 + int(rng.integers(16, 40))
        col = tuple(int(c) for c in rng.integers(90, 255, size=3))
        cv2.rectangle(img, (x0, y0), (x1, y1), col, thickness=2)
    for _ in range(20):
        pt = (int(rng.integers(18, w - 18)), int(rng.integers(18, h - 18)))
        cv2.circle(img, pt, int(rng.integers(5, 14)), (240, 200, 60), thickness=2)
    cv2.putText(img, "S08 CHART", (28, h // 2), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (255, 255, 255), 3)
    return img


def _encode_frames(frames: list[np.ndarray], out_mp4: Path, fps: int = 10) -> None:
    cv2 = pytest.importorskip("cv2")
    fdir = out_mp4.parent / f"{out_mp4.stem}_frames"
    fdir.mkdir(parents=True, exist_ok=True)
    for i, fr in enumerate(frames):
        cv2.imwrite(str(fdir / f"f_{i:04d}.png"), fr)
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-nostdin", "-y",
            "-framerate", str(fps), "-i", str(fdir / "f_%04d.png"),
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-threads", "1", str(out_mp4),
        ],
        check=True,
    )


def _render_transformed(card: np.ndarray, *, cw: int = 480, ch: int = 360, scale: float = 1.0, dx: float = 0.0, dy: float = 0.0, angle: float = 0.0) -> np.ndarray:
    cv2 = pytest.importorskip("cv2")
    h, w = card.shape[:2]
    M = cv2.getRotationMatrix2D((w * 0.5, h * 0.5), angle, scale)
    M[0, 2] += (cw * 0.5 - w * 0.5) + dx
    M[1, 2] += (ch * 0.5 - h * 0.5) + dy
    return cv2.warpAffine(card, M, (cw, ch), borderValue=(12, 14, 18))


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg required")
def test_slow_zoom_not_static_and_matches_v14_s08_range(tmp_path: Path):
    card = _make_textured_card()
    # Mirror V14 S08: slow zoom from 100.5% to 104.0% (+3.5%) across 4 seconds (40 frames at 10 fps).
    n = 40
    frames = [
        _render_transformed(card, scale=1.005 + (1.040 - 1.005) * (i / (n - 1)))
        for i in range(n)
    ]
    clip = tmp_path / "slow_zoom.mp4"
    _encode_frames(frames, clip, fps=10)

    # With source image
    res = vm.measure_layer_motion(clip, 0.0, 4.0, source_img_bgr=card, sample_fps=1.0)
    assert res["move_type"] == "zoom_in"
    assert res["is_static"] is False
    assert 99.5 <= res["scale_start_pct"] <= 101.5
    assert 103.0 <= res["scale_end_pct"] <= 105.0
    assert res["window"] is not None

    # Without source image (frame-to-frame drift): still MUST NOT read as static!
    res_drift = vm.measure_layer_motion(clip, 0.0, 4.0, source_img_bgr=None, sample_fps=1.0)
    assert res_drift["move_type"] == "zoom_in"
    assert res_drift["is_static"] is False


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg required")
def test_static_pan_and_rotate_detection(tmp_path: Path):
    card = _make_textured_card(seed=23)
    # Static
    s_clip = tmp_path / "static.mp4"
    _encode_frames([_render_transformed(card, scale=1.0) for _ in range(20)], s_clip, fps=10)
    assert vm.measure_layer_motion(s_clip, 0.0, 2.0, source_img_bgr=card, sample_fps=2.0)["move_type"] == "static"

    # Pan
    p_clip = tmp_path / "pan.mp4"
    _encode_frames([_render_transformed(card, dx=30.0 * (i / 19.0)) for i in range(20)], p_clip, fps=10)
    p_res = vm.measure_layer_motion(p_clip, 0.0, 2.0, source_img_bgr=card, sample_fps=2.0)
    assert p_res["move_type"] == "pan" and p_res["dx_norm"] > 0.04

    # Rotate
    r_clip = tmp_path / "rot.mp4"
    _encode_frames([_render_transformed(card, angle=5.0 * (i / 19.0)) for i in range(20)], r_clip, fps=10)
    r_res = vm.measure_layer_motion(r_clip, 0.0, 2.0, source_img_bgr=card, sample_fps=2.0)
    assert r_res["move_type"] == "rotate" and abs(r_res["drot_deg"]) >= 3.0


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg required")
def test_layer_entrance_and_exit_glow_circle_window(tmp_path: Path):
    cv2 = pytest.importorskip("cv2")
    # 4s shot at 10 fps: glow circle visible from 1.2s (frame 12) to 2.8s (frame 28).
    frames = []
    for i in range(40):
        fr = np.full((240, 320, 3), (12, 16, 22), dtype=np.uint8)
        if 12 <= i <= 28:
            cv2.circle(fr, (160, 120), 38, (60, 220, 255), thickness=6)
        frames.append(fr)
    clip = tmp_path / "glow.mp4"
    _encode_frames(frames, clip, fps=10)

    win = vm.detect_layer_window(clip, 0.0, 4.0, region_norm=(0.35, 0.3, 0.65, 0.7), sample_fps=5.0, diff_thresh=10.0)
    assert win["status"] == "measured"
    assert abs(win["enter_s"] - 1.2) <= 0.3
    assert abs(win["exit_s"] - 2.8) <= 0.3


def test_text_entrance_exit_assigns_shot_id_and_hold():
    items = [
        {"words": "HOOK", "box": [0.1, 0.2, 0.9, 0.35], "first_s": 0.2, "last_s": 1.6, "color": "#ffffff", "size_pct_height": 15.0},
        {"words": "PAYOFF", "box": [0.1, 0.6, 0.9, 0.75], "first_s": 3.0, "last_s": 4.8, "color": "#ffe600", "size_pct_height": 15.0},
    ]
    out = vm.text_entrance_exit(items, cuts=[2.5], duration_s=5.0)
    assert out[0]["shot_id"] == "S01" and out[0]["enter_s"] == 0.2 and out[0]["exit_s"] == 1.6 and out[0]["hold_s"] == 1.4
    assert out[1]["shot_id"] == "S02" and out[1]["enter_s"] == 3.0 and out[1]["exit_s"] == 4.8 and out[1]["hold_s"] == 1.8


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg required")
def test_detect_sfx_onsets_measured_and_not_measured(tmp_path: Path):
    sr = 16000
    t = np.arange(sr * 3, dtype=np.float32) / float(sr)
    sig = np.zeros_like(t)
    planted = [0.5, 1.4, 2.4]
    rng = np.random.default_rng(7)
    for ts in planted:
        i0 = int(ts * sr)
        burst = np.exp(-np.arange(int(0.06 * sr)) / (0.015 * sr)) * rng.normal(0.0, 0.6, int(0.06 * sr))
        sig[i0:i0 + burst.size] += burst.astype(np.float32)

    wav_path = tmp_path / "sfx.wav"
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(np.clip(sig * 32767.0, -32768, 32767).astype(np.int16).tobytes())

    res = vm.detect_sfx_onsets(wav_path, sample_rate=sr)
    assert res["status"] == "measured" and res["count"] >= 3
    for ts in planted:
        assert any(abs(o - ts) <= 0.08 for o in res["onsets_s"]), (ts, res["onsets_s"])

    # Video with NO audio stream -> explicitly marked "not measured"!
    silent_mp4 = tmp_path / "no_audio.mp4"
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-nostdin", "-y",
            "-f", "lavfi", "-i", "color=black:s=64x64:r=10:d=1",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-threads", "1", str(silent_mp4),
        ],
        check=True,
    )
    res_no_audio = vm.detect_sfx_onsets(silent_mp4)
    assert res_no_audio["status"] == "not measured" and res_no_audio["count"] == 0
