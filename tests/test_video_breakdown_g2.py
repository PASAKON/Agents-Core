"""Offline unit tests for G2-S1 one-command resumable video breakdown pipe."""
from __future__ import annotations

import csv
import io
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import video_breakdown_g2 as g2  # noqa: E402


def _make_synth_clip(path: Path, dur_s: float = 4.0) -> None:
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-nostdin", "-y",
            "-f", "lavfi", "-i", f"color=black:s=160x120:r=30:d={dur_s/2}",
            "-f", "lavfi", "-i", f"color=white:s=160x120:r=30:d={dur_s/2}",
            "-f", "lavfi", "-i", f"sine=frequency=440:duration={dur_s}",
            "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]",
            "-map", "[v]", "-map", "2:a",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-threads", "1", str(path),
        ],
        check=True,
    )


def test_remote_worker_syntax():
    compile(g2.REMOTE_SINGLE_WORKER, "g2_worker.py", "exec")


def test_retention_map_21_columns_external_and_owned():
    bd = {
        "clip_id": "T1",
        "duration_s": 5.0,
        "cuts": [2.0],
        "speech": [{"start_s": 0.2, "end_s": 3.5, "text": "ทดสอบ"}],
        "text": [{"start_s": 1.0, "end_s": 3.0, "text": "คำโปรย"}],
    }
    # Outside clip: none_external + blank retention columns
    csv_ext, sum_ext, map_ext = g2.build_retention_outputs(
        breakdown=bd, platform="tiktok", channel="external", video_id="ext1",
        retention_entry=None, retention_source="none_external",
    )
    assert map_ext is None
    rows_ext = list(csv.DictReader(io.StringIO(csv_ext)))
    assert tuple(rows_ext[0].keys()) == g2.RETENTION_MAP_COLS
    assert len(g2.RETENTION_MAP_COLS) == 21
    assert all(r["retention_source"] == "none_external" for r in rows_ext)
    assert all(r["retention_pct"] == "" and r["delta_1s_pct"] == "" and r["drop_flag"] == "" for r in rows_ext)
    assert sum_ext["views"] == "not measured" and sum_ext["hold_3s"] == "not measured"

    # Owned clip with real retention curve
    entry = {
        "video_id": "own1",
        "duration_s": 5.0,
        "views": 1200,
        "saves": 12,
        "shares": 6,
        "new_followers": 3,
        "avg_watch_time_s": 3.1,
        "traffic_sources": {"for_you": 95.4, "search": 1.2, "following": 1.9, "profile": None},
        "retention_curve": [
            {"t_s": 0, "pct": 100.0},
            {"t_s": 1, "pct": 80.0},
            {"t_s": 2, "pct": 60.0},
            {"t_s": 3, "pct": 55.0},
            {"t_s": 4, "pct": 50.0},
            {"t_s": 5, "pct": 48.0},
        ],
    }
    csv_own, sum_own, map_own = g2.build_retention_outputs(
        breakdown=bd, platform="tiktok", channel="mypasakon", video_id="own1",
        retention_entry=entry, retention_source="tiktok_studio_cdp",
    )
    assert map_own is not None and map_own[3] == 55.0
    rows_own = list(csv.DictReader(io.StringIO(csv_own)))
    assert rows_own[1]["delta_1s_pct"] == "-20.00" and rows_own[1]["drop_flag"] == "KILL_DROP"
    assert rows_own[2]["edit_event"] == "cut" and rows_own[2]["shot_id"] == "S02"
    assert sum_own["pass_3d_1k"] is True and sum_own["hold_3s"] == 55.0 and sum_own["drop_3s_to_5s"] == -7.0
    assert sum_own["search_pct"] == 1.2 and sum_own["for_you_pct"] == 95.4 and sum_own["following_pct"] == 1.9
    assert sum_own["top_3_drop_seconds"][0]["t_s"] in (1, 2)
    assert sum_ext["search_pct"] == "not measured" and sum_ext["for_you_pct"] == "not measured" and sum_ext["following_pct"] == "not measured"


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="ffmpeg required")
def test_pipeline_resumable_and_loud_failures(tmp_path: Path):
    pytest.importorskip("cv2", reason="contact sheets need OpenCV")
    clip = tmp_path / "c.mp4"
    _make_synth_clip(clip, dur_s=4.0)
    cuts_j = tmp_path / "cuts.json"
    speech_j = tmp_path / "speech.json"
    ocr_j = tmp_path / "ocr.json"
    cuts_j.write_text(json.dumps({"duration_s": 4.0, "cuts": [2.0]}), encoding="utf-8")
    speech_j.write_text(json.dumps({"duration_s": 4.0, "segs": [{"start_s": 0.1, "end_s": 3.5, "text": "สวัสดี"}]}), encoding="utf-8")
    ocr_j.write_text(json.dumps({"boxes": []}), encoding="utf-8")

    # 1. Missing cuts source must fail loudly (non-zero, no silent fallback)
    out_fail = tmp_path / "out_fail"
    rc_fail = g2._cli([str(clip), "--out", str(out_fail), "--whisper-json", str(speech_j), "--skip-ocr"])
    assert rc_fail != 0
    assert not (out_fail / "retention_map.csv").exists()

    # 2. Duration mismatch (>2s) must fail loudly before writing retention_map.csv
    bad_speech = tmp_path / "bad_speech.json"
    bad_speech.write_text(json.dumps({"duration_s": 9.0, "segs": []}), encoding="utf-8")
    out_bad = tmp_path / "out_bad"
    rc_bad = g2._cli([str(clip), "--out", str(out_bad), "--cuts-json", str(cuts_j), "--whisper-json", str(bad_speech), "--skip-ocr"])
    assert rc_bad != 0
    assert not (out_bad / "retention_map.csv").exists()

    # 3. Full run succeeds and writes all 5 outputs; second run skips all finished parts
    out_ok = tmp_path / "out_ok"
    rc1 = g2._cli([
        str(clip), "--out", str(out_ok), "--clip-id", "SYN",
        "--channel", "external", "--video-id", "syn1",
        "--cuts-json", str(cuts_j), "--whisper-json", str(speech_j), "--ocr-json", str(ocr_j),
    ])
    assert rc1 == 0
    for fn in ("breakdown.json", "shot_summary.tsv", "retention_map.csv", "retention_summary.json", "EDIT-BRIEF.md"):
        assert (out_ok / fn).is_file()
    brief = (out_ok / "EDIT-BRIEF.md").read_text(encoding="utf-8")
    assert "unverified" in brief and "not measured" in brief
    assert "## Pictures: fill in from sheets/" in brief
    assert "- `S01` `0.00–2.00s`: " in brief and "- `S02` `2.00–4.00s`: " in brief
    # When only loudness_lufs is present, sfx_n and beat_n MUST print "not measured", never "0"
    shot_rows = (out_ok / "shot_summary.tsv").read_text(encoding="utf-8").strip().splitlines()
    cols = shot_rows[1].split("\t")
    assert cols[5] == "not measured" and cols[6] == "not measured"

    # Second run works even without re-passing --cuts-json/--whisper-json (resumes from state.json)
    rc2 = g2._cli([str(clip), "--out", str(out_ok), "--clip-id", "SYN", "--channel", "external", "--video-id", "syn1"])
    assert rc2 == 0
    assert (out_ok / "sheets" / "SYN_sheet_01.jpg").is_file()
    assert (out_ok / "sheets" / "shot_palettes.json").is_file()


def test_local_guarded_command_uses_flock_and_memory_cap(monkeypatch, tmp_path: Path):
    seen = []
    class _R:
        returncode = 0
    def fake_run(cmd, **kw):
        seen.append(cmd)
        return _R()
    monkeypatch.setattr(g2.subprocess, "run", fake_run)
    g2._run_local_guarded(["echo", "ok"])
    assert seen
    cmd = seen[0]
    assert cmd[0] == "flock" and cmd[1] == "/opt/MoonieXHQ/Work/video-breakdown-g2/heavy.lock"
    assert "systemd-run" in cmd and "MemoryMax=2500M" in cmd and "MemorySwapMax=0" in cmd
    assert "nice" in cmd and "-n" in cmd and "15" in cmd

    # Missing venv fails loudly
    with pytest.raises(RuntimeError, match="local venv missing"):
        g2._run_local_worker("cuts", tmp_path / "x.mp4", tmp_path / "o.json", venv_py=tmp_path / "no_venv")


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="ffmpeg required")
def test_stage_order_early_brief_skip_ocr_rerun_and_single_pass_sheets(monkeypatch, tmp_path: Path):
    pytest.importorskip("cv2", reason="contact sheets need OpenCV")
    clip = tmp_path / "s.mp4"
    _make_synth_clip(clip, dur_s=4.0)
    cuts_j = tmp_path / "cuts.json"
    speech_j = tmp_path / "speech.json"
    ocr_j = tmp_path / "ocr.json"
    cuts_j.write_text(json.dumps({"duration_s": 4.0, "cuts": [2.0]}), encoding="utf-8")
    speech_j.write_text(json.dumps({"duration_s": 4.0, "segs": [{"start_s": 0.1, "end_s": 3.5, "text": "ทดสอบ"}]}), encoding="utf-8")
    ocr_j.write_text(json.dumps({"boxes": [{"t": 1.0, "box": [0.1, 0.7, 0.9, 0.78], "text": "คำโปรย", "conf": 0.95}]}), encoding="utf-8")

    # 1. Stage order: cuts, contact_sheets, camera_loudness BEFORE speech; early brief written with "still running"
    assert g2.ALL_STAGES.index("cuts") < g2.ALL_STAGES.index("contact_sheets") < g2.ALL_STAGES.index("camera_loudness") < g2.ALL_STAGES.index("speech") < g2.ALL_STAGES.index("subtitle_band")

    out_early = tmp_path / "out_early"
    # Omit --whisper-json so speech fails loudly AFTER sheets + camera_loudness + early brief
    rc_early = g2._cli([str(clip), "--out", str(out_early), "--clip-id", "ERL", "--cuts-json", str(cuts_j), "--skip-ocr"])
    assert rc_early != 0
    assert (out_early / "sheets" / "ERL_sheet_01.jpg").is_file()
    assert (out_early / "shot_summary.tsv").is_file()
    assert (out_early / "EDIT-BRIEF.md").is_file()
    assert "still running" in (out_early / "EDIT-BRIEF.md").read_text(encoding="utf-8")
    assert not (out_early / "retention_map.csv").exists()

    # 2. --skip-ocr marks subtitle_band skipped; a later run WITHOUT --skip-ocr MUST re-run it
    out_sk = tmp_path / "out_sk"
    rc_sk1 = g2._cli([
        str(clip), "--out", str(out_sk), "--clip-id", "SK",
        "--channel", "external", "--video-id", "sk1",
        "--cuts-json", str(cuts_j), "--whisper-json", str(speech_j), "--skip-ocr",
    ])
    assert rc_sk1 == 0
    st1 = json.loads((out_sk / "state.json").read_text(encoding="utf-8"))
    assert st1["parts"]["subtitle_band"].get("skipped") is True
    assert "skipped by --skip-ocr" in (out_sk / "EDIT-BRIEF.md").read_text(encoding="utf-8")

    rc_sk2 = g2._cli([
        str(clip), "--out", str(out_sk), "--clip-id", "SK",
        "--channel", "external", "--video-id", "sk1",
        "--ocr-json", str(ocr_j),
    ])
    assert rc_sk2 == 0
    st2 = json.loads((out_sk / "state.json").read_text(encoding="utf-8"))
    assert not st2["parts"]["subtitle_band"].get("skipped")
    sb2 = json.loads((out_sk / "parts" / "subtitle_band.json").read_text(encoding="utf-8"))
    assert "unverified" in sb2["status"]
    assert "unverified" in (out_sk / "EDIT-BRIEF.md").read_text(encoding="utf-8")

    # 3. Single-pass contact sheets must NOT shell out to ffmpeg per shot
    ff_calls = []
    real_run = g2.subprocess.run
    def spy_run(cmd, *a, **kw):
        if isinstance(cmd, (list, tuple)) and cmd and cmd[0] == "ffmpeg":
            ff_calls.append(cmd)
        return real_run(cmd, *a, **kw)
    monkeypatch.setattr(g2.subprocess, "run", spy_run)
    meta = g2.generate_contact_sheets(clip, [2.0], 4.0, tmp_path / "one_pass_sheets", clip_id="OP")
    assert ff_calls == []
    assert meta["shots"] == 2 and Path(meta["sheets"][0]).is_file()


def test_unmeasured_parts_never_fake_silence_or_zero_and_skip_speech_reruns(monkeypatch, tmp_path: Path):
    # 1. Pure data check: unmeasured cuts/speech/text/camera_move -> "not measured" everywhere (never "silence", never "0")
    bd_sparse = {
        "schema_version": "g1.v1",
        "clip_id": "SP",
        "tool": "g2.s1",
        "result": "test",
        "clock_fps": 30,
        "duration_s": 4.0,
        "source_duration_s": 4.0,
        "source_sha256": "a" * 64,
        "runtime_min": 0.1,
        "measured_parts": [],
        "cuts": [],
    }
    csv_sp, sum_sp, _ = g2.build_retention_outputs(
        breakdown=bd_sparse, platform="tiktok", channel="external", video_id="sp1",
        retention_entry=None, retention_source="none_external",
    )
    rows_sp = list(csv.DictReader(io.StringIO(csv_sp)))
    assert all(r["audio_event"] == "not measured" for r in rows_sp)
    assert all(r["transcript_text"] == "not measured" for r in rows_sp)
    assert all(r["edit_event"] == "not measured" for r in rows_sp)
    assert all(r["visual_beat"] == "not measured" for r in rows_sp)
    assert all(r["on_screen_text"] == "not measured" for r in rows_sp)
    brief_sp = g2.render_edit_brief_md(
        breakdown=bd_sparse,
        shot_summary_tsv="shot\tstart\tend\tdur\tdrop_pts\tsfx_n\tbeat_n\tspeech_sample\tocr_sample\n",
        retention_summary=sum_sp,
        text_status="not measured (skipped)",
        tuning_note="test",
        part_minutes={},
        speech_status="not measured (skipped)",
        cuts_engine="TransNetV2 (winbox CPU)",
        speech_engine="faster-whisper turbo (local)",
        text_engine="—",
    )
    assert "Freezes (>=1.5 s detected):** `not measured`" in brief_sp
    assert "subject_motion=`not measured`" in brief_sp
    assert "TransNetV2 (winbox CPU)" in brief_sp
    assert "faster-whisper turbo (local)" in brief_sp

    # 2. Fast local speech settings: cpu_threads=3, beam_size=1, temperature=0.0, condition_on_previous_text=False
    seen_cmd = []
    def fake_guarded(cmd, **kw):
        seen_cmd.append(cmd)
        Path(cmd[-1]).write_text(json.dumps({"ok": True, "segs": [], "duration_s": 4.0}), encoding="utf-8")
    monkeypatch.setattr(g2, "_run_local_guarded", fake_guarded)
    g2._run_local_speech_turbo(tmp_path / "x.mp4", tmp_path / "sp.json")
    py_src = seen_cmd[0][2]
    assert "cpu_threads=3" in py_src
    assert "beam_size=1" in py_src
    assert "temperature=0.0" in py_src
    assert "condition_on_previous_text=False" in py_src


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="ffmpeg required")
def test_skip_speech_flag_and_later_rerun(tmp_path: Path):
    pytest.importorskip("cv2", reason="contact sheets need OpenCV")
    clip = tmp_path / "ss.mp4"
    _make_synth_clip(clip, dur_s=4.0)
    cuts_j = tmp_path / "cuts.json"
    speech_j = tmp_path / "speech.json"
    cuts_j.write_text(json.dumps({"duration_s": 4.0, "cuts": [2.0]}), encoding="utf-8")
    speech_j.write_text(json.dumps({"duration_s": 4.0, "model": "turbo", "segs": [{"start_s": 0.1, "end_s": 3.5, "text": "สวัสดีครับ"}]}), encoding="utf-8")

    out = tmp_path / "out_ss"
    rc1 = g2._cli([
        str(clip), "--out", str(out), "--clip-id", "SS",
        "--channel", "external", "--video-id", "ss1",
        "--cuts-json", str(cuts_j), "--skip-speech", "--skip-ocr",
    ])
    assert rc1 == 0
    st1 = json.loads((out / "state.json").read_text(encoding="utf-8"))
    assert st1["parts"]["speech"].get("skipped") is True
    assert "not measured (skipped)" in (out / "EDIT-BRIEF.md").read_text(encoding="utf-8")
    tsv1 = (out / "shot_summary.tsv").read_text(encoding="utf-8").strip().splitlines()
    assert tsv1[1].split("\t")[7] == "not measured"
    rows1 = list(csv.DictReader((out / "retention_map.csv").open(encoding="utf-8")))
    assert all(r["audio_event"] == "not measured" and r["transcript_text"] == "not measured" for r in rows1)

    # Later run WITHOUT --skip-speech MUST re-run speech and rewrite outputs
    rc2 = g2._cli([
        str(clip), "--out", str(out), "--clip-id", "SS",
        "--channel", "external", "--video-id", "ss1",
        "--whisper-json", str(speech_j), "--skip-ocr",
    ])
    assert rc2 == 0
    st2 = json.loads((out / "state.json").read_text(encoding="utf-8"))
    assert not st2["parts"]["speech"].get("skipped")
    brief2 = (out / "EDIT-BRIEF.md").read_text(encoding="utf-8")
    assert "measured (unverified transcript" in brief2
    assert "faster-whisper turbo (whisper-json)" in brief2
    tsv2 = (out / "shot_summary.tsv").read_text(encoding="utf-8").strip().splitlines()
    assert "สวัสดีครับ" in tsv2[1].split("\t")[7]


def test_cmo_sheet_sampling_accent_ruler_and_flash_fade_tag(tmp_path: Path):
    from PIL import Image

    # 1. Sampling rule: <=4s -> 3 frames; >4s -> ~1 frame every 2s (max 6)
    ts_short = g2.shot_sample_times(0.0, 3.5)
    assert len(ts_short) == 3
    ts_s03 = g2.shot_sample_times(4.43, 12.53)  # 8.10s -> 5 frames (~2s apart)
    assert len(ts_s03) == 5 and all(4.43 < t < 12.53 for t in ts_s03)
    ts_long = g2.shot_sample_times(0.0, 30.0)
    assert len(ts_long) == 6

    # 2. Saturated accent colour picks vivid red/gold on dark background; grayscale -> None
    dark_with_red = Image.new("RGB", (60, 60), (10, 12, 14))
    for x in range(20, 35):
        for y in range(20, 35):
            dark_with_red.putpixel((x, y), (235, 30, 45))
    acc = g2.saturated_accent_hex(dark_with_red)
    assert acc is not None and acc.startswith("#") and int(acc[1:3], 16) > 180
    assert g2.saturated_accent_hex(Image.new("RGB", (20, 20), (30, 30, 30))) is None

    # 3. Faint 10% left-edge ruler alters left edge pixels of copy without mutating original
    solid = Image.new("RGB", (216, 384), (10, 10, 12))
    ruled = g2.draw_left_ruler(solid)
    assert solid.getpixel((4, int(round(384 * 0.1)))) == (10, 10, 12)
    assert ruled.getpixel((4, int(round(384 * 0.1)))) != (10, 10, 12)
    assert ruled.getpixel((180, int(round(384 * 0.1)))) == (10, 10, 12)

    # 4. EDIT-BRIEF tags shots < 0.4s as flash/fade while keeping the cut
    bd_fl = {
        "schema_version": "g1.v1",
        "clip_id": "FL",
        "tool": "g2.s1",
        "result": "test",
        "clock_fps": 30,
        "duration_s": 5.0,
        "source_duration_s": 5.0,
        "source_sha256": "b" * 64,
        "runtime_min": 0.1,
        "measured_parts": ["cuts"],
        "cuts": [2.0, 2.25],
    }
    tsv_fl = g2.g1.render_shot_summary_tsv(bd_fl)
    brief_fl = g2.render_edit_brief_md(
        breakdown=bd_fl,
        shot_summary_tsv=tsv_fl,
        retention_summary={"retention_source": "none_external", "views": "not measured", "hold_3s": "not measured", "hold_5s": "not measured", "hold_10s": "not measured", "top_3_drop_seconds": []},
        text_status="not measured (skipped)",
        tuning_note="test",
        part_minutes={},
        speech_status="not measured (skipped)",
    )
    assert "`S02` `2.00–2.25s` `flash/fade`" in brief_fl
    assert tsv_fl.strip().splitlines()[2].split("\t")[9] == "flash/fade"
    assert len(tsv_fl.strip().splitlines()) == 4  # header + 3 shots (cut kept)


def test_outer_border_frame_detection():
    from PIL import Image, ImageDraw

    bordered = []
    for col in ((220, 60, 40), (40, 180, 90), (50, 90, 220), (200, 180, 50)):
        im = Image.new("RGB", (216, 384), (10, 14, 18))
        ImageDraw.Draw(im).rectangle([10, 10, 205, 373], fill=col)
        bordered.append(im)
    res_yes = g2.detect_outer_border_frame(bordered)
    assert res_yes["border_frame_detected"] is True
    assert res_yes["border_hex"] == "#0A0E12"
    assert res_yes["border_px_est_1080p"] > 0

    plain = [Image.new("RGB", (216, 384), (120, 120, 120)) for _ in range(4)]
    res_no = g2.detect_outer_border_frame(plain)
    assert res_no["border_frame_detected"] is False
    assert res_no["border_hex"] is None


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="ffmpeg required")
def test_classify_cut_transitions_and_raw_assets_match(tmp_path: Path):
    pytest.importorskip("cv2", reason="requires OpenCV")

    # 1. White-flash cut: 1.5s dark -> 0.1s white (3 frames) -> 1.5s mid-gray
    flash_clip = tmp_path / "flash.mp4"
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-nostdin", "-y",
            "-f", "lavfi", "-i", "color=c=#101820:s=160x120:r=30:d=1.5",
            "-f", "lavfi", "-i", "color=c=#FFFFFF:s=160x120:r=30:d=0.1",
            "-f", "lavfi", "-i", "color=c=#305070:s=160x120:r=30:d=1.5",
            "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0[v]",
            "-map", "[v]", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-threads", "1", str(flash_clip),
        ],
        check=True,
    )
    tr = g2.classify_cut_transitions(flash_clip, [1.55])
    assert tr[2]["transition_kind"] == "white_flash"
    assert tr[2]["flash_frames"] >= 1
    assert tr[2]["transition_frames"] >= 1

    # 2. Raw assets sub-clip match (source_in_s)
    assets_dir = tmp_path / "assets"
    assets_dir.mkdir()
    raw_a = assets_dir / "broll_a.mp4"
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-nostdin", "-y",
            "-f", "lavfi", "-i", "color=c=#101820:s=160x120:r=30:d=1.5",
            "-f", "lavfi", "-i", "color=c=#D08020:s=160x120:r=30:d=1.5",
            "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]",
            "-map", "[v]", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-threads", "1", str(raw_a),
        ],
        check=True,
    )
    edit_clip = tmp_path / "edit.mp4"
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-nostdin", "-y",
            "-f", "lavfi", "-i", "color=c=#D08020:s=160x120:r=30:d=1.5",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-threads", "1", str(edit_clip),
        ],
        check=True,
    )
    matches = g2.match_shots_to_raw_assets(edit_clip, [], 1.5, assets_dir)
    assert 1 in matches
    assert matches[1]["matched_asset"] == "broll_a.mp4"
    assert matches[1]["source_in_s"] >= 1.0
    assert matches[1]["asset_match_diff"] < 22.0


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="ffmpeg required")
def test_g21_band_luma_lower_bg_exit_and_clone_loudness_target(tmp_path: Path):
    pytest.importorskip("cv2", reason="requires OpenCV")
    from PIL import Image, ImageDraw

    # Build a synthetic 2-shot clip: Shot 1 has a bright lower-third graphic; Shot 2 is pure dark.
    s1_png = tmp_path / "s1.png"
    s2_png = tmp_path / "s2.png"
    im1 = Image.new("RGB", (216, 384), (10, 12, 16))
    ImageDraw.Draw(im1).ellipse([-20, 240, 236, 440], fill=(200, 190, 160))
    im1.save(s1_png)
    im2 = Image.new("RGB", (216, 384), (10, 12, 16))
    im2.save(s2_png)

    clip = tmp_path / "g21.mp4"
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-nostdin", "-y",
            "-loop", "1", "-t", "1.5", "-i", str(s1_png),
            "-loop", "1", "-t", "1.5", "-i", str(s2_png),
            "-f", "lavfi", "-i", "sine=frequency=440:duration=3.0",
            "-filter_complex", "[0:v]fps=30[v0];[1:v]fps=30[v1];[v0][v1]concat=n=2:v=1:a=0[v]",
            "-map", "[v]", "-map", "2:a",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-threads", "1", str(clip),
        ],
        check=True,
    )
    meta = g2.generate_contact_sheets(clip, [1.5], 3.0, tmp_path / "sheets", clip_id="G21")
    pal = json.loads(Path(meta["palettes_file"]).read_text(encoding="utf-8"))
    assert pal["S01"]["band_luma"]["lower"] > 90.0
    assert pal["S02"]["band_luma"]["lower"] < 20.0
    assert "LOWER_BG_EXIT" in pal["S02"]["layout_events"]

    bd = {
        "schema_version": "g1.v1",
        "clip_id": "G21",
        "tool": "g2.s1",
        "result": "test",
        "clock_fps": 30,
        "duration_s": 3.0,
        "source_duration_s": 3.0,
        "source_sha256": "c" * 64,
        "runtime_min": 0.1,
        "measured_parts": ["cuts", "sfx_beats"],
        "cuts": [1.5],
        "sfx_beats": {"loudness_lufs": -20.4},
    }
    brief = g2.render_edit_brief_md(
        breakdown=bd,
        shot_summary_tsv="shot\tstart\tend\tdur\tdrop_pts\tsfx_n\tbeat_n\tspeech_sample\tocr_sample\n",
        retention_summary={"retention_source": "none_external", "views": "not measured", "hold_3s": "not measured", "hold_5s": "not measured", "hold_10s": "not measured", "top_3_drop_seconds": []},
        text_status="not measured (skipped)",
        tuning_note="test",
        part_minutes={},
        speech_status="not measured (skipped)",
        shot_palettes=pal,
    )
    assert "LOWER_BG_EXIT" in brief
    assert "bands(U/M/L)=" in brief
    assert "Clone loudness target" in brief
    assert "-20.4 LUFS" in brief
    assert "-14.0 LUFS" in brief


def test_g21_hero_bbox_pct_tilted_card():
    pytest.importorskip("cv2", reason="requires OpenCV")
    import math
    from PIL import Image, ImageDraw

    w, h = 400, 700
    card_w, card_h = 0.55 * w, 0.40 * h
    angle_deg = -6.0
    rad = math.radians(angle_deg)
    cx, cy = w * 0.5, h * 0.45
    corners = []
    for sx, sy in ((-0.5, -0.5), (0.5, -0.5), (0.5, 0.5), (-0.5, 0.5)):
        dx, dy = sx * card_w, sy * card_h
        rx = dx * math.cos(rad) - dy * math.sin(rad)
        ry = dx * math.sin(rad) + dy * math.cos(rad)
        corners.append((cx + rx, cy + ry))

    im = Image.new("RGB", (w, h), (12, 14, 18))
    ImageDraw.Draw(im).polygon(corners, fill=(240, 240, 242))
    hb = g2.compute_hero_bbox_pct(im)
    assert 52.0 <= hb["w_pct"] <= 58.0, hb
    assert 37.0 <= hb["h_pct"] <= 43.0, hb
    assert 47.0 <= hb["x_pct"] <= 53.0, hb
    assert 42.0 <= hb["y_pct"] <= 48.0, hb
    assert -8.0 <= hb["tilt_deg"] <= -4.0, hb
