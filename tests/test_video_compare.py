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
    pytest.importorskip("cv2")
    orig = tmp_path / "s_orig.mp4"
    reb = tmp_path / "s_reb.mp4"
    _make_video(orig, cut_s=2.0, lower_box_x=20, with_audio_burst=False)
    _make_video(reb, cut_s=2.1, lower_box_x=20, with_audio_burst=False)
    samples, oc, rc, _om, _rm = vc._stream_pair_metrics(orig, reb, stream_fps=30.0, sample_fps=10.0, chunk_frames=32)
    assert len(samples) >= 35
    assert len(oc) == 1 and 1.9 <= oc[0] <= 2.1
    assert len(rc) == 1 and 2.0 <= rc[0] <= 2.2
    assert vc._safe_pearson(
        __import__("numpy").array([1, 2, 3], dtype=__import__("numpy").uint8),
        __import__("numpy").array([2, 4, 6], dtype=__import__("numpy").uint8),
    ) > 0.999


def test_quality_gate_anti_gaming_and_skill_ab_csv(tmp_path: Path):
    # G2-S1 Round 1 anti-gaming: 89.77% sim, 13/34 cuts (38.2%), edge_corr=0.145 -> MUST FAIL
    g_fail = vc.evaluate_quality_gate(
        visual_similarity_pct=89.77,
        orig_cuts=34,
        matched_cuts=13,
        edge_corr=0.145,
        worst_moment_min_sim_pct=70.2,
        round_num=1,
        max_rounds=3,
    )
    assert g_fail["gate_passed"] is False
    assert g_fail["visual_error_pct"] == 10.23
    assert g_fail["cut_match_pct"] == 38.24
    assert g_fail["next_action"] == "FIX_NEXT_ROUND"

    # Gaming high sim 96% with low edge_corr 0.40 -> STILL FAIL
    g_r3 = vc.evaluate_quality_gate(
        visual_similarity_pct=96.0,
        orig_cuts=10,
        matched_cuts=9,
        edge_corr=0.40,
        worst_moment_min_sim_pct=80.0,
        round_num=3,
        max_rounds=3,
    )
    assert g_r3["gate_passed"] is False
    assert g_r3["checks"]["edge_corr"] is False
    assert g_r3["next_action"] == "STOP_MAX_3_ROUNDS_ESCALATE_SKILL"

    # True pass on all 4 metrics (and <3 orig cuts skips cut floor)
    g_pass = vc.evaluate_quality_gate(
        visual_similarity_pct=95.5,
        orig_cuts=2,
        matched_cuts=0,
        edge_corr=0.72,
        worst_moment_min_sim_pct=82.0,
        round_num=2,
        max_rounds=3,
    )
    assert g_pass["gate_passed"] is True
    assert g_pass["next_action"] == "PASS_SHIP"

    # Append CSV row atomically with exact 1:1 CGO header
    import csv
    ab_csv = tmp_path / "edit-skill-ab.csv"
    cj = tmp_path / "compare.json"
    vc._append_skill_ab_csv(
        ab_csv,
        clip_id="S1",
        channel="black_liquidity",
        skill_name="CMO_Procedure_BlackLiquidity_Cut",
        skill_version="v7.8",
        arm="baseline",
        gate=g_fail,
        lufs_diff_db=-0.4,
        compare_json_path=cj,
    )
    vc._append_skill_ab_csv(
        ab_csv,
        clip_id="S1",
        channel="black_liquidity",
        skill_name="CMO_Procedure_BlackLiquidity_Cut",
        skill_version="v7.9",
        arm="candidate",
        gate=g_pass,
        lufs_diff_db="not measured",
        compare_json_path=cj,
    )
    with ab_csv.open(encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 2
    assert tuple(rows[0].keys()) == vc.SKILL_AB_COLUMNS
    assert rows[0]["gate_passed"] == "false" and rows[0]["cut_match_pct"] == "38.24" and rows[0]["lufs_diff_db"] == "-0.4"
    assert rows[1]["gate_passed"] == "true" and rows[1]["round"] == "2" and rows[1]["lufs_diff_db"] == ""


# ---------------------------------------------------------------------------
# VIDEO-283133 V1 honest comparison fixtures (synthetic, $0, no media in git)
# ---------------------------------------------------------------------------

def _make_rich_clip(
    path: Path,
    *,
    duration_s: float = 3.0,
    audio_freq: float = 440.0,
    with_audio: bool = True,
    silent_audio: bool = False,
    freeze_from_s: float | None = None,
    motion_box: tuple[int, int, int, int] = (20, 40, 50, 40),
    motion_mode: str = "slide",
    with_text: bool = True,
    flat_drawing: bool = False,
    extra_cut_s: float | None = None,
    crf: int = 23,
    preset: str = "ultrafast",
) -> None:
    """Create a 180x320 30fps synthetic clip with textured background, text strokes, moving window, and voice-like audio."""
    cv2 = pytest.importorskip("cv2")
    import numpy as np
    import wave

    w, h, fps = 180, 320, 30
    n_frames = max(1, int(round(duration_s * fps)))
    rng = np.random.default_rng(12345)
    # Rich photo-like multi-frequency background texture (high content-tile std & edge energy).
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    photo_r = np.clip(50 + 35 * np.sin(xx / 7.0) * np.cos(yy / 9.0) + rng.normal(0, 14, (h, w)), 0, 255)
    photo_g = np.clip(55 + 30 * np.cos(xx / 5.5 + yy / 11.0) + rng.normal(0, 14, (h, w)), 0, 255)
    photo_b = np.clip(70 + 35 * np.sin((xx + yy) / 8.0) + rng.normal(0, 14, (h, w)), 0, 255)
    photo_bg = np.stack([photo_r, photo_g, photo_b], axis=2).astype(np.uint8)
    flat_bg = np.full((h, w, 3), (40, 42, 45), dtype=np.uint8)
    cv2.rectangle(flat_bg, (30, 80), (150, 210), (90, 92, 95), thickness=2)
    cv2.circle(flat_bg, (90, 140), 28, (100, 105, 110), thickness=2)
    base_bg = flat_bg if flat_drawing else photo_bg

    # Build RGB frames directly in memory (3.0s @ 180x320x30fps = ~15 MB).
    frames = bytearray()
    frozen_bytes: bytes | None = None
    mx, my, mw, mh = motion_box
    for i in range(n_frames):
        t = i / fps
        if freeze_from_s is not None and t >= freeze_from_s and frozen_bytes is not None:
            frames.extend(frozen_bytes)
            continue
        fr = base_bg.copy()
        if extra_cut_s is not None and t >= extra_cut_s:
            fr = np.roll(fr, 40, axis=0)
            fr[:, :, 0] = np.clip(fr[:, :, 0].astype(np.int16) + 95, 0, 255).astype(np.uint8)
        if motion_mode == "slide":
            shift = int(round((t * 35.0) % max(1, mw)))
            stripe = np.zeros((mh, mw, 3), dtype=np.uint8)
            for sx in range(0, mw, 10):
                col_x = (sx + shift) % mw
                cv2.rectangle(stripe, (col_x, 0), (min(mw - 1, col_x + 4), mh - 1), (80, 210, 235), thickness=-1)
            fr[my : my + mh, mx : mx + mw] = stripe
        if with_text:
            y0, y1 = 235, 265
            cv2.rectangle(fr, (18, y0), (162, y1), (24, 20, 20), thickness=-1)
            for lx in range(24, 156, 8):
                cv2.rectangle(fr, (lx, y0 + 6), (lx + 3, y1 - 6), (245, 245, 245), thickness=-1)
                if (lx // 8) % 2 == 0:
                    cv2.line(fr, (lx, y0 + 14), (lx + 6, y0 + 14), (245, 245, 245), thickness=2)
        fb = fr.tobytes()
        if freeze_from_s is not None and frozen_bytes is None and t >= freeze_from_s:
            frozen_bytes = fb
        frames.extend(fb)

    wav_path = path.with_suffix(".wav")
    cmd = [
        "ffmpeg", "-v", "error", "-nostdin", "-y",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", str(fps), "-i", "pipe:0",
    ]
    if with_audio:
        sr = 16000
        n_samp = int(round(duration_s * sr))
        if silent_audio:
            pcm = np.zeros(n_samp, dtype=np.int16)
        else:
            ts = np.arange(n_samp, dtype=np.float32) / sr
            sig = 0.35 * np.sin(2.0 * np.pi * audio_freq * ts) * (0.5 + 0.5 * np.sin(2.0 * np.pi * 3.0 * ts))
            pcm = np.clip(sig * 32767.0, -32767, 32767).astype(np.int16)
        with wave.open(str(wav_path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(pcm.tobytes())
        cmd += ["-i", str(wav_path), "-map", "0:v", "-map", "1:a", "-c:a", "aac", "-b:a", "64k"]
    else:
        cmd += ["-map", "0:v", "-an"]
    cmd += [
        "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
        "-pix_fmt", "yuv420p", "-threads", "1", str(path),
    ]
    subprocess.run(cmd, input=bytes(frames), check=True)
    wav_path.unlink(missing_ok=True)


@pytest.fixture(scope="module")
def rich_orig(tmp_path_factory: pytest.TempPathFactory) -> Path:
    p = tmp_path_factory.mktemp("v1_orig") / "orig.mp4"
    _make_rich_clip(p, duration_s=3.0, audio_freq=440.0, crf=18, preset="ultrafast")
    return p


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="ffmpeg required")
def test_v1_self_match_with_mismatched_preset_cuts_and_reencode_pass(rich_orig: Path, tmp_path: Path):
    pytest.importorskip("cv2")
    reenc = tmp_path / "reenc.mp4"
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(rich_orig),
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "28", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "64k", "-threads", "1", str(reenc),
        ],
        check=True,
    )
    bogus_cuts = tmp_path / "cuts.json"
    bogus_cuts.write_text(json.dumps({"cuts": [1.0, 2.0]}), encoding="utf-8")

    rep_self = vc.compare_videos(rich_orig, rich_orig, tmp_path / "out_self", cuts_json=bogus_cuts, sample_fps=10.0, write_sheets=False)
    assert rep_self["gate_version"] == vc.vcc.GATE_VERSION
    assert rep_self["cut_alignment"]["shot_bounds_source"] == "preset_cuts_json"
    assert rep_self["cut_alignment"]["orig_count"] == rep_self["cut_alignment"]["rebuild_count"]
    assert rep_self["quality_gate"]["gate_passed"] is True, rep_self["quality_gate"]
    assert rep_self["quality_gate"]["next_action"] == "PASS_SHIP"

    rep_re = vc.compare_videos(rich_orig, reenc, tmp_path / "out_re", sample_fps=5.0, write_sheets=False)
    assert rep_re["quality_gate"]["gate_passed"] is True, rep_re["quality_gate"]
    assert rep_re["audio_diff"]["waveform_corr"] >= 0.90


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="ffmpeg required")
def test_v1_frozen_shot_wrong_window_and_missing_text_fail(rich_orig: Path, tmp_path: Path):
    pytest.importorskip("cv2")
    frozen = tmp_path / "frozen.mp4"
    wrong_win = tmp_path / "wrong_win.mp4"
    no_text = tmp_path / "no_text.mp4"
    _make_rich_clip(frozen, duration_s=3.0, motion_box=(20, 40, 50, 40), freeze_from_s=0.1, with_text=True)
    _make_rich_clip(wrong_win, duration_s=3.0, motion_box=(110, 140, 50, 40), with_text=True)
    _make_rich_clip(no_text, duration_s=3.0, motion_box=(20, 40, 50, 40), with_text=False)

    rep_frz = vc.compare_videos(rich_orig, frozen, tmp_path / "out_frz", sample_fps=5.0, write_sheets=True)
    assert rep_frz["quality_gate"]["gate_passed"] is False
    assert rep_frz["quality_gate"]["checks"]["motion_not_frozen"] is False
    assert any("motion_frozen" in s["failed_checks"] for s in rep_frz["visual_diff"]["per_shot"])
    assert (tmp_path / "out_frz" / "sheets" / "worst_moments_strips.jpg").is_file()

    rep_win = vc.compare_videos(rich_orig, wrong_win, tmp_path / "out_win", sample_fps=5.0, write_sheets=False)
    assert rep_win["quality_gate"]["gate_passed"] is False
    assert rep_win["quality_gate"]["checks"]["motion_window"] is False

    rep_txt = vc.compare_videos(rich_orig, no_text, tmp_path / "out_txt", sample_fps=5.0, write_sheets=False)
    assert rep_txt["quality_gate"]["gate_passed"] is False
    assert rep_txt["quality_gate"]["checks"]["text_regions"] is False
    assert any("text_missing" in s["failed_checks"] for s in rep_txt["visual_diff"]["per_shot"])


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="ffmpeg required")
def test_v1_wrong_take_no_sound_cutoff_tail_flat_drawing_and_extra_cut_fail(rich_orig: Path, tmp_path: Path):
    pytest.importorskip("cv2")
    wrong_take = tmp_path / "wrong_take.mp4"
    no_audio = tmp_path / "no_audio.mp4"
    silent = tmp_path / "silent.mp4"
    cutoff = tmp_path / "cutoff.mp4"
    flat = tmp_path / "flat.mp4"
    extra_cut = tmp_path / "extra_cut.mp4"
    _make_rich_clip(wrong_take, duration_s=3.0, audio_freq=731.0)
    _make_rich_clip(no_audio, duration_s=3.0, with_audio=False)
    _make_rich_clip(silent, duration_s=3.0, with_audio=True, silent_audio=True)
    _make_rich_clip(cutoff, duration_s=2.2, audio_freq=440.0)
    _make_rich_clip(flat, duration_s=3.0, flat_drawing=True)
    _make_rich_clip(extra_cut, duration_s=3.0, extra_cut_s=1.5)

    r_wt = vc.compare_videos(rich_orig, wrong_take, tmp_path / "o_wt", sample_fps=5.0, write_sheets=False)
    assert r_wt["quality_gate"]["gate_passed"] is False
    assert r_wt["quality_gate"]["checks"]["audio_waveform"] is False

    r_na = vc.compare_videos(rich_orig, no_audio, tmp_path / "o_na", sample_fps=5.0, write_sheets=False)
    assert r_na["quality_gate"]["gate_passed"] is False
    assert r_na["quality_gate"]["checks"]["audio_present"] is False

    r_si = vc.compare_videos(rich_orig, silent, tmp_path / "o_si", sample_fps=5.0, write_sheets=False)
    assert r_si["quality_gate"]["gate_passed"] is False
    assert r_si["quality_gate"]["checks"]["audio_present"] is False

    r_co = vc.compare_videos(rich_orig, cutoff, tmp_path / "o_co", sample_fps=5.0, write_sheets=False)
    assert r_co["quality_gate"]["gate_passed"] is False
    assert r_co["quality_gate"]["checks"]["duration_match"] is False

    r_fl = vc.compare_videos(rich_orig, flat, tmp_path / "o_fl", sample_fps=5.0, write_sheets=False)
    assert r_fl["quality_gate"]["gate_passed"] is False
    assert r_fl["quality_gate"]["checks"]["tile_ssim_mean"] is False
    assert r_fl["quality_gate"]["checks"]["tile_edge_corr"] is False

    r_ec = vc.compare_videos(rich_orig, extra_cut, tmp_path / "o_ec", sample_fps=5.0, write_sheets=False)
    assert r_ec["quality_gate"]["gate_passed"] is False
    assert r_ec["quality_gate"]["checks"]["cut_precision_pct"] is False
    assert r_ec["quality_gate"]["extra_cuts"] >= 1
