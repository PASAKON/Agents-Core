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


# ---------------------------------------------------------------------------
# VIDEO-283133 V1 review 1 fixes (v2.honest.2)
# ---------------------------------------------------------------------------

def test_v1_review1_cli_starts_from_tmp_and_rejects_bad_profile(rich_orig: Path, tmp_path: Path):
    script = ROOT / "tools" / "video_compare.py"
    # 1. --help with cwd=tmp_path (proves lib import sits below sys.path insert)
    r_help = subprocess.run([sys.executable, str(script), "--help"], cwd=tmp_path, capture_output=True, text=True, check=False)
    assert r_help.returncode == 0, r_help.stderr
    assert "--profile" in r_help.stdout

    # 2. Unknown profile stops the command
    r_bad = subprocess.run(
        [sys.executable, str(script), "--orig", str(rich_orig), "--rebuild", str(rich_orig),
         "--out", str(tmp_path / "bad"), "--profile", "bogus_mode"],
        cwd=tmp_path, capture_output=True, text=True, check=False,
    )
    assert r_bad.returncode != 0

    # 3. Short synthetic pair via real CLI subprocess with cwd=tmp_path
    out_dir = tmp_path / "cli_out"
    r_run = subprocess.run(
        [sys.executable, str(script), "--orig", str(rich_orig), "--rebuild", str(rich_orig),
         "--out", str(out_dir), "--sample-fps", "5", "--no-sheets"],
        cwd=tmp_path, capture_output=True, text=True, check=False,
    )
    assert r_run.returncode == 0, r_run.stderr
    summary = json.loads(r_run.stdout.strip().splitlines()[-1])
    assert summary["gate_version"] == vc.vcc.GATE_VERSION
    assert summary["profile"] == "same_source"
    assert summary["gate_passed"] is True
    assert (out_dir / "compare.json").is_file()
    assert (out_dir / "COMPARE-REPORT.md").is_file()


def test_v1_review1_not_measured_checks_never_pass(monkeypatch: pytest.MonkeyPatch):
    import numpy as np

    # 1. Empty PCM (failed decode) -> not_measured, waveform_corr None
    wf = vc.vcc.waveform_best_corr(np.zeros(0, np.float32), np.zeros(0, np.float32))
    assert wf["status"] == "not_measured" and wf["waveform_corr"] is None

    # 2. Missing cv2 -> text check returns not_measured
    monkeypatch.setattr(vc.vcc, "_import_cv2", lambda: None)
    g = np.full((320, 180), 20, np.float32)
    for x in range(30, 150, 6):
        g[150:170, x : x + 2] = 240
    tr = vc.vcc.check_text_regions_frame(g, np.full((320, 180), 20, np.float32))
    assert tr["status"] == "not_measured"

    # 3. One sample only -> motion not_measured
    mot = vc.vcc.evaluate_shot_motion([0.0], [np.zeros((160, 90), np.uint8)], [np.zeros((160, 90), np.uint8)])
    assert mot["motion_status"] == "not_measured" and mot["not_measured"] is True

    # 4. Gate rejects unmeasured audio, unmeasured LUFS (when both have sound), unmeasured text, unmeasured motion
    gate = vc.vcc.evaluate_honest_gate(
        profile="same_source",
        visual_similarity_pct=99.0, orig_cuts=0, reb_cuts=0, matched_cuts=0,
        edge_corr=0.95, worst_moment_min_sim_pct=98.0,
        tile_ssim_mean=0.95, tile_ssim_p10=0.90, tile_edge_corr=0.95,
        frozen_shots=0, wrong_motion_shots=0, unmeasured_motion_shots=1,
        missing_text_shots=0, unmeasured_text_shots=1,
        audio_status="measured", waveform_corr=0.99, lufs_diff="not measured",
        missing_bursts=0, extra_bursts=0, duration_diff_s=0.0,
    )
    assert gate["gate_passed"] is False
    assert gate["checks"]["motion_measured"] is False
    assert gate["checks"]["text_regions"] is False
    assert gate["checks"]["audio_loudness"] is False

    gate_a = vc.vcc.evaluate_honest_gate(
        profile="same_source",
        visual_similarity_pct=99.0, orig_cuts=0, reb_cuts=0, matched_cuts=0,
        edge_corr=0.95, worst_moment_min_sim_pct=98.0,
        tile_ssim_mean=0.95, tile_ssim_p10=0.90, tile_edge_corr=0.95,
        frozen_shots=0, wrong_motion_shots=0, missing_text_shots=0,
        audio_status="not_measured", waveform_corr=None, lufs_diff="not measured",
        missing_bursts=0, extra_bursts=0, duration_diff_s=0.0,
    )
    assert gate_a["gate_passed"] is False
    assert gate_a["checks"]["audio_present"] is False


def _make_zoom_clip(
    path: Path,
    *,
    seed: int = 1,
    z0: float = 1.00,
    z1: float = 1.06,
    duration_s: float = 3.0,
    text_rect: tuple[int, int, int, int] | None = None,
    audio_freq: float = 440.0,
    freeze: bool = False,
) -> None:
    cv2 = pytest.importorskip("cv2")
    import numpy as np
    import wave

    w, h, fps = 180, 320, 30
    n_frames = int(round(duration_s * fps))
    raw = cv2.GaussianBlur((np.random.default_rng(seed).random((h, w)) * 255).astype(np.float32), (0, 0), 4)
    norm = ((raw - raw.min()) / max(1e-5, raw.max() - raw.min()) * 170 + 25).astype(np.uint8)
    base = np.stack([norm, norm, norm], axis=2)

    frames = bytearray()
    for i in range(n_frames):
        frac = 0.0 if freeze else (i / max(1, n_frames - 1))
        z = z0 + (z1 - z0) * frac
        M = cv2.getRotationMatrix2D((w * 0.5, h * 0.5), 0.0, float(z))
        fr = cv2.warpAffine(base, M, (w, h), borderMode=cv2.BORDER_REFLECT)
        if text_rect is not None:
            x, y, rw, rh = text_rect
            cv2.rectangle(fr, (x, y), (x + rw, y + rh), (18, 18, 22), thickness=-1)
            step = max(5, rw // 14)
            for lx in range(x + 4, x + rw - 4, step):
                cv2.rectangle(fr, (lx, y + 4), (min(x + rw - 2, lx + max(2, step // 2)), y + rh - 4), (245, 245, 245), thickness=-1)
        frames.extend(fr.tobytes())

    sr = 16000
    n_samp = int(round(duration_s * sr))
    ts = np.arange(n_samp, dtype=np.float32) / sr
    # Speech-like window active 0.3s..2.7s
    env = ((ts >= 0.3) & (ts <= duration_s - 0.3)).astype(np.float32)
    sig = 0.35 * np.sin(2.0 * np.pi * audio_freq * ts) * env
    pcm = np.clip(sig * 32767.0, -32767, 32767).astype(np.int16)
    wav_path = path.with_suffix(".wav")
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-nostdin", "-y",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", str(fps), "-i", "pipe:0",
            "-i", str(wav_path), "-map", "0:v", "-map", "1:a",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "20", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "64k", "-threads", "1", str(path),
        ],
        input=bytes(frames),
        check=True,
    )
    wav_path.unlink(missing_ok=True)


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="ffmpeg required")
def test_v1_review1_zoom_direction_amount_and_licensed_remake_profile(tmp_path: Path):
    pytest.importorskip("cv2")
    orig_z = tmp_path / "zoom_orig.mp4"
    rev_z = tmp_path / "zoom_rev.mp4"
    weak_z = tmp_path / "zoom_weak.mp4"
    swap_ok = tmp_path / "swap_ok.mp4"
    swap_small_txt = tmp_path / "swap_small_txt.mp4"
    swap_shift_txt = tmp_path / "swap_shift_txt.mp4"
    swap_frozen = tmp_path / "swap_frozen.mp4"

    box_ok = (20, 235, 140, 28)
    _make_zoom_clip(orig_z, seed=1, z0=1.00, z1=1.06, text_rect=box_ok, audio_freq=440.0)
    _make_zoom_clip(rev_z, seed=1, z0=1.06, z1=1.00, text_rect=box_ok, audio_freq=440.0)
    _make_zoom_clip(weak_z, seed=1, z0=1.00, z1=1.02, text_rect=box_ok, audio_freq=440.0)
    # Different picture (seed=2) and different voice freq (650 Hz), same layout/move/speech timing!
    _make_zoom_clip(swap_ok, seed=2, z0=1.00, z1=1.06, text_rect=box_ok, audio_freq=650.0)
    _make_zoom_clip(swap_small_txt, seed=2, z0=1.00, z1=1.06, text_rect=(48, 241, 84, 17), audio_freq=650.0)
    _make_zoom_clip(swap_shift_txt, seed=2, z0=1.00, z1=1.06, text_rect=(20, 185, 140, 28), audio_freq=650.0)
    _make_zoom_clip(swap_frozen, seed=2, z0=1.00, z1=1.06, text_rect=box_ok, audio_freq=650.0, freeze=True)

    # 1. Wrong direction (1.06->1.00) fails with shot named
    r_dir = vc.compare_videos(orig_z, rev_z, tmp_path / "o_dir", sample_fps=5.0, write_sheets=False)
    assert r_dir["quality_gate"]["gate_passed"] is False
    assert any("motion_direction" in s["failed_checks"] for s in r_dir["visual_diff"]["per_shot"])

    # 2. Wrong amount (1.00->1.02) fails with shot named
    r_amt = vc.compare_videos(orig_z, weak_z, tmp_path / "o_amt", sample_fps=5.0, write_sheets=False)
    assert r_amt["quality_gate"]["gate_passed"] is False
    assert any("motion_amount" in s["failed_checks"] for s in r_amt["visual_diff"]["per_shot"])

    # 3. licensed_remake with declared text box + matching layer + different photo & voice
    #    passes as MACHINE_OK_NEEDS_EYE_REVIEW (never PASS_SHIP).
    import numpy as np

    def _write_rect_layer(layer_dir: Path, rect: tuple[int, int, int, int]) -> Path:
        sd = layer_dir / "S01"
        sd.mkdir(parents=True, exist_ok=True)
        rgba = np.zeros((320, 180, 4), dtype=np.uint8)
        x, y, rw, rh = rect
        cv2 = pytest.importorskip("cv2")
        cv2.rectangle(rgba, (x, y), (x + rw, y + rh), (18, 18, 22, 255), thickness=-1)
        step = max(5, rw // 14)
        for lx in range(x + 4, x + rw - 4, step):
            cv2.rectangle(rgba, (lx, y + 4), (min(x + rw - 2, lx + max(2, step // 2)), y + rh - 4), (245, 245, 245, 255), thickness=-1)
        cv2.imwrite(str(sd / "text.png"), rgba)
        return layer_dir

    tb = tmp_path / "lr_boxes.json"
    bx, by, bw, bh = box_ok
    tb.write_text(json.dumps({
        "shots": {"S01": [{"text": "DEMO", "box": [bx / 180.0, by / 320.0, bw / 180.0, bh / 320.0], "hold_s": 1.0}]},
    }), encoding="utf-8")
    tl_ok = _write_rect_layer(tmp_path / "tl_ok", box_ok)
    tl_sm = _write_rect_layer(tmp_path / "tl_sm", (48, 241, 84, 17))
    tl_sh = _write_rect_layer(tmp_path / "tl_sh", (20, 185, 140, 28))

    out_ok = tmp_path / "o_lr_ok"
    r_ok = vc.compare_videos(
        orig_z, swap_ok, out_ok,
        profile="licensed_remake", text_boxes_json=tb, text_layers_dir=tl_ok, sample_fps=5.0, write_sheets=False,
    )
    assert r_ok["quality_gate"]["gate_passed"] is True, r_ok["quality_gate"]
    assert r_ok["quality_gate"]["next_action"] == "MACHINE_OK_NEEDS_EYE_REVIEW"
    first_line = (out_ok / "COMPARE-REPORT.md").read_text(encoding="utf-8").splitlines()[0]
    assert "NOT judged by the machine" in first_line

    # 4. licensed_remake with 60% size text -> FAIL
    r_sm = vc.compare_videos(
        orig_z, swap_small_txt, tmp_path / "o_lr_sm",
        profile="licensed_remake", text_boxes_json=tb, text_layers_dir=tl_sm, sample_fps=5.0, write_sheets=False,
    )
    assert r_sm["quality_gate"]["gate_passed"] is False
    assert r_sm["quality_gate"]["checks"]["text_regions"] is False

    # 5. licensed_remake with 15% shifted text -> FAIL
    r_sh = vc.compare_videos(
        orig_z, swap_shift_txt, tmp_path / "o_lr_sh",
        profile="licensed_remake", text_boxes_json=tb, text_layers_dir=tl_sh, sample_fps=5.0, write_sheets=False,
    )
    assert r_sh["quality_gate"]["gate_passed"] is False
    assert r_sh["quality_gate"]["checks"]["text_regions"] is False

    # 6. licensed_remake with frozen shot -> FAIL
    r_fr = vc.compare_videos(
        orig_z, swap_frozen, tmp_path / "o_lr_fr",
        profile="licensed_remake", text_boxes_json=tb, text_layers_dir=tl_ok, sample_fps=5.0, write_sheets=False,
    )
    assert r_fr["quality_gate"]["gate_passed"] is False
    assert r_fr["quality_gate"]["checks"]["motion_not_frozen"] is False


# ---------------------------------------------------------------------------
# VIDEO-283133 V1b: declared text boxes + transparent layer checks (v2.honest.3)
# ---------------------------------------------------------------------------

def test_v1b_load_text_boxes_json_and_not_measured_without_cv2(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import numpy as np

    tb = tmp_path / "boxes.json"
    tb.write_text(json.dumps({
        "shots": {
            "S1": [
                {"text": "FLY AGAIN", "box": {"x": 0.1, "y": 0.4, "w": 0.8, "h": 0.12}, "hold_s": 1.0},
                {"text": "Source: Demo", "box": [0.05, 0.9, 0.5, 0.04], "kind": "credit"},
            ],
        },
    }), encoding="utf-8")
    loaded = vc.vcc.load_text_boxes_json(tb)
    assert "S01" in loaded and len(loaded["S01"]) == 2
    assert loaded["S01"][0]["is_credit"] is False and loaded["S01"][0]["hold_s"] == 1.0
    assert loaded["S01"][1]["is_credit"] is True

    monkeypatch.setattr(vc.vcc, "_import_cv2", lambda: None)
    res = vc.vcc.check_licensed_text_shot(
        np.zeros((320, 180), dtype=np.uint8),
        np.zeros((320, 180, 4), dtype=np.uint8),
        loaded["S01"],
    )
    assert res["status"] == "not_measured" and res["reason"] == "cv2_unavailable"


def test_v1b_licensed_text_layer_and_frame_checks():
    cv2 = pytest.importorskip("cv2")
    import numpy as np

    w, h = 360, 640
    # Two totally different textured backgrounds
    bg_a = cv2.GaussianBlur((np.random.default_rng(11).random((h, w, 3)) * 255).astype(np.float32), (0, 0), 3)
    bg_b = cv2.GaussianBlur((np.random.default_rng(22).random((h, w, 3)) * 255).astype(np.float32), (0, 0), 2)

    def _make_layer(text: str, *, pos: tuple[int, int] = (40, 290), scale: float = 1.6, hide_second: bool = False):
        rgba = np.zeros((h, w, 4), dtype=np.uint8)
        words = text.split()
        x = pos[0]
        for idx, word in enumerate(words):
            if hide_second and idx == 1:
                x += int(cv2.getTextSize(word + " ", cv2.FONT_HERSHEY_SIMPLEX, scale, 4)[0][0])
                continue
            cv2.putText(rgba, word, (x, pos[1]), cv2.FONT_HERSHEY_SIMPLEX, scale, (255, 255, 255, 255), 4, cv2.LINE_AA)
            x += int(cv2.getTextSize(word + " ", cv2.FONT_HERSHEY_SIMPLEX, scale, 4)[0][0])
        return rgba

    def _comp(bg: np.ndarray, layer: np.ndarray) -> np.ndarray:
        k = layer[:, :, 3:4].astype(np.float32) / 255.0
        out = bg * (1.0 - k) + layer[:, :, :3].astype(np.float32) * k
        return cv2.cvtColor(out.clip(0, 255).astype(np.uint8), cv2.COLOR_BGR2GRAY).astype(np.float32)

    layer_ok = _make_layer("FLY AGAIN")
    bb = vc.vcc.alpha_bbox_norm(layer_ok)
    assert bb is not None
    exp = [{"text": "FLY AGAIN", "box": bb, "is_credit": False}]

    # 1. Same text layer on a different picture -> PASS (0 false alarm)
    assert vc.vcc.check_licensed_text_shot(_comp(bg_b, layer_ok), layer_ok, exp)["status"] == "ok"

    # 2. Text 25% smaller (scaled around its own box center) -> FAIL
    cx = (bb[0] + 0.5 * bb[2]) * w
    cy = (bb[1] + 0.5 * bb[3]) * h
    layer_sm = cv2.warpAffine(layer_ok, cv2.getRotationMatrix2D((cx, cy), 0.0, 0.75), (w, h))
    q_sm = vc.vcc.check_licensed_text_shot(_comp(bg_b, layer_sm), layer_sm, exp)
    assert q_sm["status"] == "missing_text" and "size(" in q_sm["reason"]

    # 3. Credit line 25% smaller (centered) -> size excluded -> PASS
    exp_cred = [{"text": "Source: SpaceX", "box": bb, "is_credit": True}]
    assert vc.vcc.check_licensed_text_shot(_comp(bg_b, layer_sm), layer_sm, exp_cred)["status"] == "ok"

    # 4. Text moved 10% (64 px on 640 px) -> FAIL
    M = np.float32([[1, 0, 0], [0, 1, 64]])
    layer_sh = cv2.warpAffine(layer_ok, M, (w, h))
    q_sh = vc.vcc.check_licensed_text_shot(_comp(bg_b, layer_sh), layer_sh, exp)
    assert q_sh["status"] == "missing_text" and "shifted(" in q_sh["reason"]

    # 5. One word missing from rendered frame while layer_ok has both words -> FAIL
    layer_missing_word = _make_layer("FLY AGAIN", hide_second=True)
    q_mw = vc.vcc.check_licensed_text_shot(_comp(bg_b, layer_missing_word), layer_ok, exp)
    assert q_mw["status"] == "missing_text"

    # 6. Layer has text but no declared box -> not_measured
    q_nb = vc.vcc.check_licensed_text_shot(_comp(bg_a, layer_ok), layer_ok, [])
    assert q_nb["status"] == "not_measured" and q_nb["reason"] == "layer_has_text_without_box"

    # 7. Missing layer when box is declared -> missing_text
    q_ml = vc.vcc.check_licensed_text_shot(_comp(bg_b, np.zeros_like(layer_ok)), None, exp)
    assert q_ml["status"] == "missing_text"


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="ffmpeg required")
def test_v1b_compare_videos_licensed_remake_requires_boxes_and_draws_sheet(tmp_path: Path):
    cv2 = pytest.importorskip("cv2")
    import numpy as np

    orig = tmp_path / "orig.mp4"
    reb = tmp_path / "reb.mp4"
    _make_zoom_clip(orig, seed=1, z0=1.00, z1=1.06, duration_s=2.0, text_rect=None, audio_freq=440.0)
    _make_zoom_clip(reb, seed=2, z0=1.00, z1=1.06, duration_s=2.0, text_rect=None, audio_freq=650.0)

    # Without --text-boxes json -> MUST be not_measured and FAIL!
    r_no_json = vc.compare_videos(
        orig, reb, tmp_path / "o_no_json", profile="licensed_remake", sample_fps=5.0, write_sheets=False,
    )
    assert r_no_json["gate_version"] == "v2.honest.3"
    assert r_no_json["quality_gate"]["gate_passed"] is False
    assert r_no_json["quality_gate"]["checks"]["text_regions"] is False
    assert r_no_json["quality_gate"]["unmeasured_text_shots"] >= 1

    # With --text-boxes (no text shot) + --text-layers + --draw-boxes -> PASSES & writes sheet!
    tb = tmp_path / "boxes.json"
    tb.write_text(json.dumps({"shots": {"S01": []}}), encoding="utf-8")
    tl = tmp_path / "layers"
    (tl / "S01").mkdir(parents=True)
    cv2.imwrite(str(tl / "S01" / "text.png"), np.zeros((320, 180, 4), dtype=np.uint8))

    out_ok = tmp_path / "o_ok"
    r_ok = vc.compare_videos(
        orig, reb, out_ok,
        profile="licensed_remake",
        text_boxes_json=tb,
        text_layers_dir=tl,
        draw_boxes=True,
        sample_fps=5.0,
        write_sheets=False,
    )
    assert r_ok["quality_gate"]["gate_passed"] is True, r_ok["quality_gate"]
    assert r_ok["quality_gate"]["next_action"] == "MACHINE_OK_NEEDS_EYE_REVIEW"
    assert (out_ok / "sheets" / "orig_text_boxes.jpg").is_file()


def test_v1b_review1_grouping_tin_validation_and_sheet_all_shots(tmp_path: Path):
    cv2 = pytest.importorskip("cv2")
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont

    # 1. Strict JSON validation: bad row, bad shot value, bad t_in all raise naming the shot
    bad_row = tmp_path / "bad_row.json"
    bad_row.write_text(json.dumps({
        "S01": [
            {"text": "OK", "box": [0.1, 0.1, 0.5, 0.1]},
            {"text": "BAD", "box": ["x"]},
        ],
    }), encoding="utf-8")
    with pytest.raises(ValueError, match="S01"):
        vc.vcc.load_text_boxes_json(bad_row)

    bad_shot = tmp_path / "bad_shot.json"
    bad_shot.write_text(json.dumps({"S03": "oops"}), encoding="utf-8")
    with pytest.raises(ValueError, match="S03"):
        vc.vcc.load_text_boxes_json(bad_shot)

    bad_tin = tmp_path / "bad_tin.json"
    bad_tin.write_text(json.dumps({"S02": [{"text": "A", "box": [0.1, 0.1, 0.5, 0.1], "t_in": "soon"}]}), encoding="utf-8")
    with pytest.raises(ValueError, match="S02"):
        vc.vcc.load_text_boxes_json(bad_tin)

    bad_layer = tmp_path / "bad_layer.json"
    bad_layer.write_text(json.dumps({"S04": [{"text": "A", "box": [0.1, 0.1, 0.5, 0.1], "layer": "../x.png"}]}), encoding="utf-8")
    with pytest.raises(ValueError, match="S04"):
        vc.vcc.load_text_boxes_json(bad_layer)

    good_layer = tmp_path / "good_layer.json"
    good_layer.write_text(json.dumps({"S25": [{"text": "FILE", "box": [0.1, 0.1, 0.5, 0.1], "layer": "obj_dossier_sheet.png"}]}), encoding="utf-8")
    assert vc.vcc.load_text_boxes_json(good_layer)["S25"][0]["layer"] == "obj_dossier_sheet.png"

    # 2. Tight multi-line boxes (like S41: 0.01 gap) + wide word gap (like S36) + undeclared_text
    w, h = 360, 640
    bg = np.full((h, w, 3), 30, dtype=np.uint8)

    def _draw_box_glyphs(rgba: np.ndarray, text: str, box: tuple[float, float, float, float]):
        x, y, bw, bh = box
        x0, y0 = round(x * w), round(y * h)
        pw, ph = max(2, round(bw * w)), max(2, round(bh * h))
        # Draw solid left/right blocks inside the declared box to simulate wide word gap cleanly
        rgba[y0 : y0 + ph, x0 : x0 + max(2, pw // 3)] = (255, 255, 255, 255)
        rgba[y0 : y0 + ph, x0 + pw - max(2, pw // 3) : x0 + pw] = (255, 255, 255, 255)

    def _comp_gray(layer: np.ndarray) -> np.ndarray:
        k = layer[:, :, 3:4].astype(np.float32) / 255.0
        out = bg.astype(np.float32) * (1.0 - k) + layer[:, :, :3].astype(np.float32) * k
        return cv2.cvtColor(out.clip(0, 255).astype(np.uint8), cv2.COLOR_BGR2GRAY).astype(np.float32)

    tight_exp = [
        {"text": "LIKE", "box": (0.28, 0.43, 0.44, 0.10), "is_credit": False},
        {"text": "SHARE", "box": (0.19, 0.54, 0.62, 0.10), "is_credit": False},
        {"text": "FOLLOW", "box": (0.14, 0.65, 0.72, 0.11), "is_credit": False},
        {"text": "SEE YOU NEXT TIME", "box": (0.26, 0.77, 0.48, 0.055), "is_credit": False},
    ]
    L_tight = np.zeros((h, w, 4), dtype=np.uint8)
    for e in tight_exp:
        _draw_box_glyphs(L_tight, e["text"], e["box"])
    r_tight = vc.vcc.check_licensed_text_shot(_comp_gray(L_tight), L_tight, tight_exp)
    assert r_tight["status"] == "ok", r_tight

    # Wide word gap (like S36 NO   SUN): left & right blocks separated by 33% of box width
    wide_exp = [{"text": "NO SUN", "box": (0.13, 0.12, 0.74, 0.11), "is_credit": False}]
    L_wide = np.zeros((h, w, 4), dtype=np.uint8)
    _draw_box_glyphs(L_wide, "NO SUN", wide_exp[0]["box"])
    r_wide = vc.vcc.check_licensed_text_shot(_comp_gray(L_wide), L_wide, wide_exp)
    assert r_wide["status"] == "ok", r_wide

    # Extra undeclared text far (> 0.08) from every declared box -> FAIL with undeclared_text
    L_extra = L_wide.copy()
    L_extra[500:540, 100:260] = (255, 255, 255, 255)
    r_extra = vc.vcc.check_licensed_text_shot(_comp_gray(L_extra), L_extra, wide_exp)
    assert r_extra["status"] == "missing_text"
    assert any("undeclared_text" in iss["reason"] for iss in r_extra["issues"]), r_extra

    # 3. entry_frames for staggered t_in: line 1 visible on frame 0, line 2 visible on frame 1 only
    stagger_exp = [
        {"text": "TOP", "box": (0.20, 0.15, 0.60, 0.08), "is_credit": False},
        {"text": "BOT", "box": (0.20, 0.70, 0.60, 0.08), "is_credit": False},
    ]
    L_both = np.zeros((h, w, 4), dtype=np.uint8)
    L_top = np.zeros((h, w, 4), dtype=np.uint8)
    L_bot = np.zeros((h, w, 4), dtype=np.uint8)
    _draw_box_glyphs(L_top, "TOP", stagger_exp[0]["box"])
    _draw_box_glyphs(L_bot, "BOT", stagger_exp[1]["box"])
    L_both = np.maximum(L_top, L_bot)
    r_stag_ok = vc.vcc.check_licensed_text_shot(
        _comp_gray(L_top), L_both, stagger_exp, entry_frames=[_comp_gray(L_top), _comp_gray(L_bot)],
    )
    assert r_stag_ok["status"] == "ok", r_stag_ok
    r_stag_fail = vc.vcc.check_licensed_text_shot(
        _comp_gray(L_top), L_both, stagger_exp, entry_frames=[_comp_gray(L_top), _comp_gray(L_top)],
    )
    assert r_stag_fail["status"] == "missing_text", r_stag_fail

    # 4. --draw-boxes sheet draws ALL shots (> 40: 42 shots -> 11 rows of 4)
    per_shot_42 = [{"shot": i, "start_s": float(i - 1), "end_s": float(i)} for i in range(1, 43)]
    frames_42 = [np.zeros((384, 216, 3), dtype=np.uint8) for _ in range(42)]
    sheet_out = tmp_path / "orig_text_boxes.jpg"
    vc._render_orig_text_boxes_sheet(frames_42, per_shot_42, {f"S{i:02d}": [] for i in range(1, 43)}, sheet_out)
    im = Image.open(sheet_out)
    expected_h = 11 * (22 + 384 + 8) + 8
    assert im.size[1] == expected_h, f"expected 11 rows ({expected_h}px), got {im.size}"


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="ffmpeg required")
def test_v1b_review1_missing_shot_key_and_tin_bounds(tmp_path: Path):
    cv2 = pytest.importorskip("cv2")
    import numpy as np

    orig = tmp_path / "orig.mp4"
    reb = tmp_path / "reb.mp4"
    _make_zoom_clip(orig, seed=1, z0=1.00, z1=1.06, duration_s=2.0, text_rect=None, audio_freq=440.0)
    _make_zoom_clip(reb, seed=2, z0=1.00, z1=1.06, duration_s=2.0, text_rect=None, audio_freq=650.0)

    # Missing shot key S01 with NO layer file -> not_measured (must NOT pass as no_text!)
    tb_miss = tmp_path / "miss.json"
    tb_miss.write_text(json.dumps({"S99": []}), encoding="utf-8")
    tl_empty = tmp_path / "layers_empty"
    tl_empty.mkdir()
    r_miss = vc.compare_videos(
        orig, reb, tmp_path / "o_miss",
        profile="licensed_remake", text_boxes_json=tb_miss, text_layers_dir=tl_empty, sample_fps=5.0, write_sheets=False,
    )
    assert r_miss["quality_gate"]["gate_passed"] is False
    assert r_miss["quality_gate"]["unmeasured_text_shots"] >= 1
    assert r_miss["visual_diff"]["per_shot"][0]["text_status"] == "not_measured"

    # t_in outside shot bounds -> ValueError naming shot
    tb_oob = tmp_path / "oob.json"
    tb_oob.write_text(json.dumps({"S01": [{"text": "LATE", "box": [0.1, 0.1, 0.5, 0.1], "t_in": 9.5}]}), encoding="utf-8")
    with pytest.raises(ValueError, match="S01"):
        vc.compare_videos(
            orig, reb, tmp_path / "o_oob",
            profile="licensed_remake", text_boxes_json=tb_oob, text_layers_dir=tl_empty, sample_fps=5.0, write_sheets=False,
        )


def test_licensed_remake_loudness_checks_posting_standard() -> None:
    base = dict(
        visual_similarity_pct=99.0, orig_cuts=0, reb_cuts=0, matched_cuts=0,
        edge_corr=0.95, worst_moment_min_sim_pct=98.0,
        tile_ssim_mean=0.95, tile_ssim_p10=0.90, tile_edge_corr=0.95,
        frozen_shots=0, wrong_motion_shots=0, unmeasured_motion_shots=0,
        missing_text_shots=0, unmeasured_text_shots=0,
        audio_status="measured", waveform_corr=0.99,
        speech_timing={"status": "ok", "start_diff_s": 0.0, "end_diff_s": 0.0, "overlap": 1.0},
        missing_bursts=0, extra_bursts=0, duration_diff_s=0.0,
    )

    # -14.4 rebuild vs -20.4 orig (lufs_diff = +6.0): passes licensed_remake, fails same_source.
    lr_ok = vc.vcc.evaluate_honest_gate(profile="licensed_remake", lufs_diff=6.0, rebuild_lufs=-14.4, **base)
    assert lr_ok["checks"]["audio_loudness"] is True
    assert lr_ok["gate_passed"] is True
    assert lr_ok["next_action"] == "MACHINE_OK_NEEDS_EYE_REVIEW"

    ss_fail = vc.vcc.evaluate_honest_gate(profile="same_source", lufs_diff=6.0, rebuild_lufs=-14.4, **base)
    assert ss_fail["checks"]["audio_loudness"] is False
    assert ss_fail["gate_passed"] is False

    # -20.4 rebuild vs -20.4 orig (lufs_diff = 0.0): fails licensed_remake, passes same_source.
    lr_quiet = vc.vcc.evaluate_honest_gate(profile="licensed_remake", lufs_diff=0.0, rebuild_lufs=-20.4, **base)
    assert lr_quiet["checks"]["audio_loudness"] is False
    assert lr_quiet["gate_passed"] is False

    ss_ok = vc.vcc.evaluate_honest_gate(profile="same_source", lufs_diff=0.0, rebuild_lufs=-20.4, **base)
    assert ss_ok["checks"]["audio_loudness"] is True

    # Posting standard boundaries (-14 LUFS +/- 2) and non-numeric / bool guards.
    for val, want in ((-16.0, True), (-12.0, True), (-16.1, False), (-11.9, False), ("not measured", False), (None, False), (True, False)):
        g = vc.vcc.evaluate_honest_gate(profile="licensed_remake", lufs_diff=0.0, rebuild_lufs=val, **base)
        assert g["checks"]["audio_loudness"] is want, (val, g["checks"])

    # Report still displays orig LUFS, rebuild LUFS, and diff.
    md = vc.render_compare_report_md({
        "profile": "licensed_remake",
        "orig_probe": {"duration_s": 10.0, "fps": 30.0, "frame_count": 300},
        "rebuild_probe": {"duration_s": 10.0, "fps": 30.0, "frame_count": 300},
        "duration_diff_s": 0.0,
        "duration_diff_frames_30fps": 0.0,
        "cut_alignment": {"matched_count": 0, "orig_count": 0, "extra_rebuild_cuts": [], "median_offset_frames": None, "max_abs_offset_frames": None, "matched": []},
        "visual_diff": {"overall_similarity_pct": 50.0, "overall_luma_corr": 0.0, "overall_edge_corr": 0.0, "band_similarity_pct": {"upper": 50.0, "middle": 50.0, "lower": 50.0}, "worst_moments": [], "per_shot": []},
        "audio_diff": {"orig_lufs": -20.4, "rebuild_lufs": -14.4, "lufs_diff": 6.0, "missing_bursts": [], "extra_bursts": []},
        "quality_gate": lr_ok,
    })
    assert "`-20.4` / `-14.4` / `6.0`" in md
