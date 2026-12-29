"""VIDEO-283133 V2 PR 2 (Review 1) synthetic tests:
  - slow zoom + zoom pulse (P4: 112% and back must NOT read static)
  - pan / rotate / static
  - single matched sample -> `not_measured`, `is_static: None` (P5)
  - layer entering and staying to cut -> real `enter_s`, `exit: "at cut"` (P3)
  - multiple matched layers in `analyze_clip_motion`
  - text entrance/exit refinement (`precision_s: 0.05` with clip, `1.0` without)
  - `audio_onsets` ("mixed with voice", `likely_effect` within 0.1s of cut/entrance)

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
    # Static (must use <=0.15s gap, i.e. default 10 fps, to report static)
    s_clip = tmp_path / "static.mp4"
    _encode_frames([_render_transformed(card, scale=1.0) for _ in range(20)], s_clip, fps=10)
    assert vm.measure_layer_motion(s_clip, 0.0, 2.0, source_img_bgr=card, sample_fps=10.0)["move_type"] == "static"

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

    res = vm.detect_audio_onsets(wav_path, cuts=[0.5], entrances=[1.42], sample_rate=sr)
    assert res["status"] == "measured" and res["count"] >= 3
    assert "mixed with voice" in res["note"].lower()
    for ts in planted:
        assert any(abs(o - ts) <= 0.08 for o in res["onsets_s"]), (ts, res["onsets_s"])
    ev_cut = [e for e in res["events"] if abs(e["t_s"] - 0.5) <= 0.08]
    ev_ent = [e for e in res["events"] if abs(e["t_s"] - 1.4) <= 0.08]
    ev_far = [e for e in res["events"] if abs(e["t_s"] - 2.4) <= 0.08]
    assert ev_cut and ev_cut[0]["likely_effect"] is True and ev_cut[0]["near"] == "cut"
    assert ev_ent and ev_ent[0]["likely_effect"] is True and ev_ent[0]["near"] == "entrance"
    assert ev_far and ev_far[0]["likely_effect"] is False and ev_far[0]["near"] is None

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
    res_no_audio = vm.detect_audio_onsets(silent_mp4)
    assert res_no_audio["status"] == "not measured" and res_no_audio["count"] == 0
    assert "mixed with voice" in res_no_audio["note"].lower()


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg required")
def test_p3_layer_enters_and_stays_to_cut(tmp_path: Path):
    card = _make_textured_card(w=240, h=200, seed=31)
    # 3s shot at 10 fps: blank until 1.5s (frame 15), then card enters and stays to cut.
    frames = []
    for i in range(30):
        fr = np.full((640, 360, 3), 30, dtype=np.uint8)
        if i >= 15:
            fr[60:260, 60:300] = card
        frames.append(fr)
    clip = tmp_path / "stay.mp4"
    _encode_frames(frames, clip, fps=10)
    reg = (60 / 360, 60 / 640, 300 / 360, 260 / 640)

    win_reg = vm.detect_layer_window(clip, 0.0, 3.0, region_norm=reg)
    assert win_reg["status"] == "measured"
    assert abs(win_reg["enter_s"] - 1.5) <= 0.25
    assert win_reg["exit"] == "at cut"

    win_src = vm.detect_layer_window(clip, 0.0, 3.0, source_img_bgr=card)
    assert win_src["status"] == "measured"
    assert abs(win_src["enter_s"] - 1.5) <= 0.25
    assert win_src["exit"] == "at cut"

    win_full = vm.detect_layer_window(clip, 0.0, 3.0)
    assert win_full["status"] == "measured"
    assert abs(win_full["enter_s"] - 1.5) <= 0.25
    assert win_full["exit"] == "at cut"


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg required")
def test_review2_short_03s_punches_at_five_centres_and_wide_gap_refuses_static(tmp_path: Path):
    cv2 = pytest.importorskip("cv2")
    rng = np.random.default_rng(3)
    W, H = 360, 640
    base = np.full((H, W, 3), 40, dtype=np.uint8)
    for _ in range(120):
        x, y = int(rng.integers(0, W)), int(rng.integers(0, H))
        cv2.rectangle(base, (x, y), (x + int(rng.integers(10, 55)), y + int(rng.integers(10, 55))), tuple(int(v) for v in rng.integers(0, 255, 3)), -1)

    # 5 different 0.3s zoom punches inside 6s shots.
    for center_s in (0.8, 1.7, 2.15, 3.9, 5.2):
        p = tmp_path / f"punch_{center_s}.mp4"
        q = subprocess.Popen(
            ["ffmpeg", "-v", "error", "-y", "-threads", "1", "-f", "rawvideo", "-pix_fmt", "bgr24",
             "-s", f"{W}x{H}", "-r", "30", "-i", "-", "-pix_fmt", "yuv420p", "-preset", "ultrafast", str(p)],
            stdin=subprocess.PIPE,
        )
        for i in range(6 * 30):
            t = i / 30.0
            s = 1.0 + 0.12 * max(0.0, 1.0 - abs(t - center_s) / 0.15)
            M = cv2.getRotationMatrix2D((W / 2, H / 2), 0, s)
            q.stdin.write(cv2.warpAffine(base, M, (W, H), borderMode=cv2.BORDER_REFLECT).tobytes())
        q.stdin.close()
        q.wait()

        res = vm.measure_layer_motion(p, 0.0, 6.0)
        assert res["sample_gap_s"] is not None and res["sample_gap_s"] <= 0.15
        assert res["is_static"] is False, (center_s, res)
        assert res["move_type"] == "zoom_pulse", (center_s, res)
        assert res["scale_excursion_pct"] >= 4.0, (center_s, res)

    # Wide gap (>0.15s) on a static clip MUST report `not_measured`, NEVER `static`.
    st = tmp_path / "static.mp4"
    q = subprocess.Popen(
        ["ffmpeg", "-v", "error", "-y", "-threads", "1", "-f", "rawvideo", "-pix_fmt", "bgr24",
         "-s", f"{W}x{H}", "-r", "30", "-i", "-", "-pix_fmt", "yuv420p", "-preset", "ultrafast", str(st)],
        stdin=subprocess.PIPE,
    )
    for _ in range(6 * 30):
        q.stdin.write(base.tobytes())
    q.stdin.close()
    q.wait()
    wide = vm.measure_layer_motion(st, 0.0, 6.0, sample_fps=1.0, min_samples=8)
    assert wide["sample_gap_s"] > 0.15
    assert wide["move_type"] == "not_measured"
    assert wide["is_static"] is None


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg required")
def test_review2_camera_motion_not_entrance_but_layer_during_zoom_found(tmp_path: Path):
    cv2 = pytest.importorskip("cv2")
    rng = np.random.default_rng(12)
    W, H = 360, 640
    base = np.full((H, W, 3), 40, dtype=np.uint8)
    for _ in range(120):
        x, y = int(rng.integers(0, W)), int(rng.integers(0, H))
        cv2.rectangle(base, (x, y), (x + int(rng.integers(10, 55)), y + int(rng.integers(10, 55))), tuple(int(v) for v in rng.integers(0, 255, 3)), -1)

    def _mk(name: str, fn, sec: int = 4) -> Path:
        p = tmp_path / f"{name}.mp4"
        q = subprocess.Popen(
            ["ffmpeg", "-v", "error", "-y", "-threads", "1", "-f", "rawvideo", "-pix_fmt", "bgr24",
             "-s", f"{W}x{H}", "-r", "15", "-i", "-", "-pix_fmt", "yuv420p", "-preset", "ultrafast", str(p)],
            stdin=subprocess.PIPE,
        )
        for i in range(sec * 15):
            q.stdin.write(fn(i / 15.0).tobytes())
        q.stdin.close()
        q.wait()
        return p

    # Slow zoom (no layer) -> no_change!
    z_clip = _mk("zoom", lambda t: cv2.warpAffine(base, cv2.getRotationMatrix2D((W/2, H/2), 0, 1.0 + 0.06 * t / 4.0), (W, H), borderMode=cv2.BORDER_REFLECT))
    assert vm.detect_layer_window(z_clip, 0.0, 4.0, sample_fps=4.0)["status"] == "no_change"

    # Pan (no layer) -> no_change!
    p_clip = _mk("pan", lambda t: cv2.warpAffine(base, np.float32([[1, 0, 20 * t / 4.0], [0, 1, 0]]), (W, H), borderMode=cv2.BORDER_REFLECT))
    assert vm.detect_layer_window(p_clip, 0.0, 4.0, sample_fps=4.0)["status"] == "no_change"

    # Rotate (no layer) -> no_change!
    r_clip = _mk("rot", lambda t: cv2.warpAffine(base, cv2.getRotationMatrix2D((W/2, H/2), 4.0 * t / 4.0, 1.0), (W, H), borderMode=cv2.BORDER_REFLECT))
    assert vm.detect_layer_window(r_clip, 0.0, 4.0, sample_fps=4.0)["status"] == "no_change"

    # Layer entering at 1.5s DURING a slow zoom -> measured around 1.5s!
    card = _make_textured_card(w=180, h=160, seed=55)
    def _zoom_plus_layer(t: float) -> np.ndarray:
        fr = cv2.warpAffine(base, cv2.getRotationMatrix2D((W/2, H/2), 0, 1.0 + 0.06 * t / 4.0), (W, H), borderMode=cv2.BORDER_REFLECT)
        if t >= 1.5:
            fr[220:380, 90:270] = card
        return fr
    zl_clip = _mk("zoom_layer", _zoom_plus_layer)
    wl = vm.detect_layer_window(zl_clip, 0.0, 4.0, sample_fps=4.0)
    assert wl["status"] == "measured"
    assert abs(wl["enter_s"] - 1.5) <= 0.45
    assert wl["exit"] == "at cut"


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg required")
def test_review2_status_present_from_start_and_no_change_and_not_found(tmp_path: Path):
    card = _make_textured_card(w=240, h=200, seed=71)
    other = _make_textured_card(w=240, h=200, seed=72)
    fr = np.full((640, 360, 3), 25, dtype=np.uint8)
    fr[60:260, 60:300] = card
    clip = tmp_path / "always.mp4"
    _encode_frames([fr for _ in range(20)], clip, fps=10)
    reg = (60 / 360, 60 / 640, 300 / 360, 260 / 640)

    # Matched layer present from start (source + region) -> present_from_start
    assert vm.detect_layer_window(clip, 0.0, 2.0, source_img_bgr=card)["status"] == "present_from_start"
    assert vm.detect_layer_window(clip, 0.0, 2.0, region_norm=reg, layer_matched=True)["status"] == "present_from_start"
    # Whole frame with no change -> no_change
    assert vm.detect_layer_window(clip, 0.0, 2.0)["status"] == "no_change"
    # Searched source never matches -> not_found
    assert vm.detect_layer_window(clip, 0.0, 2.0, source_img_bgr=other)["status"] == "not_found"


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg required")
def test_review2_ref_sift_extracted_once_and_seeks_near_start(tmp_path: Path, monkeypatch):
    card = _make_textured_card(w=240, h=180, seed=81)
    fr = np.full((360, 480, 3), 20, dtype=np.uint8)
    fr[90:270, 120:360] = card
    clip = tmp_path / "long.mp4"
    _encode_frames([fr for _ in range(60)], clip, fps=10)

    calls = 0
    orig = vm._extract_features
    def _counting(*args, **kwargs):
        nonlocal calls
        calls += 1
        return orig(*args, **kwargs)
    monkeypatch.setattr(vm, "_extract_features", _counting)

    res = vm.measure_layer_motion(clip, 4.0, 6.0, source_img_bgr=card, sample_fps=10.0)
    assert calls == 1, f"expected ref SIFT extracted once, got {calls}"
    assert res["move_type"] == "static" and res["sample_gap_s"] <= 0.15


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg required")
def test_p4_zoom_pulse_not_static(tmp_path: Path):
    card = _make_textured_card(seed=37)
    n = 30
    frames = [
        _render_transformed(card, scale=1.0 + 0.12 * np.sin(np.pi * i / (n - 1)))
        for i in range(n)
    ]
    clip = tmp_path / "pulse.mp4"
    _encode_frames(frames, clip, fps=10)

    res = vm.measure_layer_motion(clip, 0.0, 3.0, source_img_bgr=None)
    assert len(res["samples"]) >= 8
    assert res["move_type"] == "zoom_pulse"
    assert res["is_static"] is False
    assert res["scale_excursion_pct"] >= 8.0


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg required")
def test_p5_single_matched_sample_is_not_measured(tmp_path: Path):
    card = _make_textured_card(w=240, h=200, seed=41)
    # 1.7s clip at 10 fps: card appears only on the very last frame (index 16).
    frames = []
    for i in range(17):
        fr = np.full((640, 360, 3), 30, dtype=np.uint8)
        if i == 16:
            fr[60:260, 60:300] = card
        frames.append(fr)
    clip = tmp_path / "one_sample.mp4"
    _encode_frames(frames, clip, fps=10)

    res = vm.measure_layer_motion(clip, 0.0, 1.7, source_img_bgr=card)
    assert len(res["samples"]) == 1
    assert res["move_type"] == "not_measured"
    assert res["is_static"] is None


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg required")
def test_analyze_clip_motion_tracks_all_matched_layers_and_audio_onsets(tmp_path: Path):
    cv2 = pytest.importorskip("cv2")
    card_a = _make_textured_card(w=240, h=180, seed=43)
    card_b = _make_textured_card(w=240, h=180, seed=47)
    p_a = tmp_path / "card_a.png"
    p_b = tmp_path / "card_b.png"
    cv2.imwrite(str(p_a), card_a)
    cv2.imwrite(str(p_b), card_b)

    frames = []
    for _ in range(20):
        fr = np.full((640, 360, 3), 24, dtype=np.uint8)
        fr[40:220, 60:300] = card_a
        fr[360:540, 60:300] = card_b
        frames.append(fr)
    clip = tmp_path / "two_layers.mp4"
    _encode_frames(frames, clip, fps=10)

    sm = {
        "shots": [
            {
                "shot_id": "S01",
                "layers": [
                    {"layer": "image", "status": "matched", "file": str(p_a), "rel_path": "card_a.png", "sha256": "aaa", "bbox_norm": [60/360, 40/640, 300/360, 220/640]},
                    {"layer": "image", "status": "matched", "file": str(p_b), "rel_path": "card_b.png", "sha256": "bbb", "bbox_norm": [60/360, 360/640, 300/360, 540/640]},
                ],
            }
        ]
    }
    res = vm.analyze_clip_motion(clip, [], 2.0, source_matches=sm)
    assert "audio_onsets" in res and "sfx_onsets" not in res
    assert "mixed with voice" in res["audio_onsets"]["note"].lower()
    layers = res["shots"][0]["layers"]
    assert len(layers) == 2
    assert {ly["rel_path"] for ly in layers} == {"card_a.png", "card_b.png"}


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg required")
def test_text_timing_refinement_precision(tmp_path: Path):
    cv2 = pytest.importorskip("cv2")
    # 3s clip at 20 fps (60 frames): white text box visible from 0.65s (f13) to 2.15s (f43).
    frames = []
    for i in range(60):
        fr = np.full((240, 320, 3), 15, dtype=np.uint8)
        if 13 <= i <= 43:
            cv2.rectangle(fr, (40, 80), (280, 140), (255, 255, 255), -1)
        frames.append(fr)
    clip = tmp_path / "txt.mp4"
    _encode_frames(frames, clip, fps=20)

    items = [{"words": "FLASH", "box": [40/320, 80/240, 280/320, 140/240], "first_s": 1.0, "last_s": 2.0}]
    coarse = vm.text_entrance_exit(items, cuts=[], duration_s=3.0)
    assert coarse[0]["precision_s"] == 1.0

    refined = vm.text_entrance_exit(items, cuts=[], duration_s=3.0, clip_path=clip)
    assert refined[0]["precision_s"] == 0.05
    assert abs(refined[0]["enter_s"] - 0.65) <= 0.12
    assert abs(refined[0]["exit_s"] - 2.15) <= 0.12
