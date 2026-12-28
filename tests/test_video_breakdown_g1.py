"""Offline unit tests for G1 video breakdown harness, schema, and scorer."""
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

from tools import video_breakdown_g1 as g1  # noqa: E402

ZERO_SHA = "0" * 64


def _base_rec(clip_id: str, tool: str, *, key_source: str | None = None, measured=None, **extra) -> dict:
    rec = {
        "schema_version": "g1.v1",
        "clip_id": clip_id,
        "tool": tool,
        "result": "test",
        "clock_fps": 30,
        "duration_s": 10.0,
        "source_sha256": ZERO_SHA,
        "runtime_min": 0.1,
        "measured_parts": list(measured or []),
    }
    if key_source is not None:
        rec["key_source"] = key_source
    rec.update(extra)
    return rec


def test_unmeasured_parts_are_never_zero_or_omitted():
    ref = _base_rec(
        "S3", "key", key_source="hand",
        measured=g1.ALL_PARTS,
        cuts=[2.0, 5.0],
        camera_move=[{"start_s": 0.0, "end_s": 5.0, "move_type": "static"}],
        subject_motion=[{"start_s": 0.0, "end_s": 5.0, "level": "medium"}],
        text=[{"start_s": 1.0, "end_s": 3.0, "text": "ทดสอบ"}],
        speech=[{"start_s": 0.0, "end_s": 4.0, "text": "สวัสดีครับ"}],
        sfx_beats={"beats_s": [1.0, 2.0], "sfx_s": [1.5], "loudness_lufs": -14.0},
        layers=[{"id": "l1", "kind": "cutout", "start_s": 0.0, "end_s": 5.0}],
    )
    pred = _base_rec("S3", "baseline", measured=["cuts"], cuts=[2.05, 5.08])
    g1.validate_record(ref)
    g1.validate_record(pred)

    res = g1.score_breakdown(pred, ref)
    assert res["scores"]["cuts"] == 100.0
    for part in ("camera_move", "subject_motion", "text", "speech", "sfx_beats", "layers"):
        assert res["scores"][part] == "not measured"
        assert res["scores"][part] != 0
    assert res["weighted_ex_color"] == "not measured"
    assert res["key_source"] == "hand"
    md = g1.render_score_table([res])
    assert md.count("not measured") == 6


def test_cut_0_1s_tolerance_and_freeze_publish_check():
    ref = _base_rec(
        "S1", "key", key_source="project",
        measured=["cuts"],
        cuts=[2.0, 6.0],
        freezes_s=[{"start_s": 4.0, "end_s": 6.0}],
    )
    # 0.09 s passes; 0.15 s misses
    pred_ok = _base_rec(
        "S1", "A", measured=["cuts"],
        cuts=[2.09, 5.91],
        freezes_s=[{"start_s": 4.1, "end_s": 6.0}],  # intentional hold in reference -> allowed
    )
    pred_miss = _base_rec(
        "S1", "B", measured=["cuts"],
        cuts=[2.15, 6.0],
        freezes_s=[{"start_s": 0.5, "end_s": 2.2}],  # unexpected freeze >= 1.5s -> flagged
    )
    r_ok = g1.score_breakdown(pred_ok, ref)
    r_miss = g1.score_breakdown(pred_miss, ref)
    assert r_ok["scores"]["cuts"] == 100.0 and r_ok["publish_freeze_ok"] is True
    assert r_miss["scores"]["cuts"] == 50.0 and r_miss["publish_freeze_ok"] is False
    assert len(r_miss["unexpected_freezes"]) == 1


def test_full_scoring_and_layers_and_thai_speech_digits():
    ref = _base_rec(
        "S3", "key", key_source="hand",
        measured=g1.ALL_PARTS,
        cuts=[2.0, 4.0],
        camera_move=[{"start_s": 0.0, "end_s": 2.0, "move_type": "zoom_in"}],
        subject_motion=[{"start_s": 0.0, "end_s": 2.0, "level": "high"}],
        text=[{"start_s": 1.0, "end_s": 2.0, "text": "ราคา 5 บาท"}],
        speech=[{"start_s": 0.0, "end_s": 3.0, "text": "กำไร 2 เท่า"}],
        sfx_beats={"beats_s": [1.0, 2.0], "sfx_s": [1.5], "loudness_lufs": -14.0},
        layers=[{"id": "a", "kind": "cutout", "start_s": 0.0, "end_s": 4.0}],
    )
    pred = _base_rec(
        "S3", "tool_x",
        measured=g1.ALL_PARTS,
        cuts=[2.02, 4.02],
        camera_move=[{"start_s": 0.0, "end_s": 2.0, "move_type": "zoom_in"}],
        subject_motion=[{"start_s": 0.0, "end_s": 2.0, "level": "high"}],
        text=[{"start_s": 1.1, "end_s": 2.0, "text": "ราคา ห้า บาท"}],
        speech=[{"start_s": 0.0, "end_s": 3.0, "text": "กำไร สอง เท่า"}],
        sfx_beats={"beats_s": [1.05, 1.98], "sfx_s": [1.65], "loudness_lufs": -14.0},
        layers=[{"id": "b", "kind": "cutout", "start_s": 0.0, "end_s": 4.0}],
    )
    res = g1.score_breakdown(pred, ref)
    for part in g1.ALL_PARTS:
        assert res["scores"][part] == 100.0
    assert res["weighted_ex_color"] == 100.0


def test_pinned_ffmpeg_commands_are_deterministic_30fps():
    src, dst = Path("/in/clip.mp4"), Path("/out/clip.mp4")
    norm = g1.pinned_normalize_cmd(src, dst)
    reenc = g1.pinned_reencode_cmd(src, dst)
    assert "fps=30,scale=trunc(iw/2)*2:trunc(ih/2)*2" in norm
    assert "fps=30,scale=trunc(iw/2)*2:trunc(ih/2)*2" in reenc
    assert "-fps_mode" in norm and "cfr" in norm
    assert "28" in reenc and "18" in norm


def test_per_second_tsv_and_missing_ref_cuts_is_not_measured():
    ref = _base_rec("S3", "key", key_source="hand", measured=["layers"], layers=[{"id": "l1", "kind": "cutout", "start_s": 0.0, "end_s": 2.0}])
    pred = _base_rec("S3", "baseline", measured=["cuts"], cuts=[1.5], duration_s=3.0)
    res = g1.score_breakdown(pred, ref)
    assert res["scores"]["cuts"] == "not measured"

    full = _base_rec(
        "S2", "A_t4", duration_s=3.0,
        measured=["cuts", "speech", "text", "sfx_beats", "camera_move"],
        cuts=[1.25],
        speech=[{"start_s": 0.5, "end_s": 2.2, "text": "สวัสดีครับ"}],
        text=[{"start_s": 1.0, "end_s": 2.0, "text": "รีเบต"}],
        sfx_beats={"beats_s": [0.5], "sfx_s": [1.2]},
        camera_move=[{"start_s": 0.0, "end_s": 3.0, "move_type": "zoom_in"}],
    )
    tsv = g1.render_per_second_tsv(full)
    lines = tsv.strip().splitlines()
    assert lines[0] == "second\tcut\tspeech\ton_screen_text\tsfx_or_beat\tcamera_move\tsubject_motion"
    assert len(lines) == 4  # header + seconds 0, 1, 2
    assert "1.25" in lines[2] and "รีเบต" in lines[2] and "sfx@1.20" in lines[2]
    assert lines[2].endswith("\tzoom_in\tnot measured")


def test_regroup_thai_words_from_real_winbox_output():
    # Exact token shape returned by faster-whisper==1.2.1 on RUN-20261227-1431-6162
    words = [
        {"start_s": 0.0, "end_s": 0.04, "word": "ศ"},
        {"start_s": 0.04, "end_s": 0.1, "word": "ั"},
        {"start_s": 0.1, "end_s": 0.1, "word": "ก"},
        {"start_s": 0.1, "end_s": 0.22, "word": "ร"},
        {"start_s": 0.22, "end_s": 0.3, "word": "ย"},
        {"start_s": 0.3, "end_s": 0.48, "word": "าน"},
        {"start_s": 6.2, "end_s": 6.44, "word": "เด"},
        {"start_s": 6.44, "end_s": 6.6, "word": "ิ"},
        {"start_s": 6.6, "end_s": 6.7, "word": "น"},
        {"start_s": 8.64, "end_s": 9.0, "word": "45"},
    ]
    grouped = g1.regroup_thai_words(words)
    assert len(grouped) == 3
    assert grouped[0]["word"] == "ศักรยาน"
    assert grouped[1]["word"] == "เดิน"
    assert grouped[2]["word"] == "45"


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="ffmpeg required")
def test_measure_baseline_and_a_cpu_on_synthetic_video(tmp_path: Path):
    pytest.importorskip("cv2")  # OpenCV is a local-only dependency, absent in CI
    src = tmp_path / "synth.mp4"
    args = ["ffmpeg", "-v", "error", "-nostdin", "-y"]
    for color in ("black", "white", "red"):
        args += ["-f", "lavfi", "-i", f"color={color}:s=160x120:r=30:d=1.5"]
    args += ["-f", "lavfi", "-i", "sine=frequency=440:duration=4.5"]
    subprocess.run(
        args + [
            "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0[v]",
            "-map", "[v]", "-map", "3:a",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-threads", "1", str(src),
        ],
        check=True,
    )
    base = g1.measure_baseline(src, "SYN", tmp_path / "base")
    a_cpu = g1.measure_a_cpu(src, "SYN", tmp_path / "a_cpu")
    assert base["measured_parts"] == ["cuts"]
    assert len(base["cuts"]) == 2
    assert base["cuts"] == pytest.approx([1.5, 3.0], abs=0.1)
    assert "camera_move" in a_cpu["measured_parts"]
    assert "subject_motion" in a_cpu["measured_parts"]
    assert "layers" not in a_cpu["measured_parts"]
    assert a_cpu["sfx_beats"]["loudness_lufs"] is not None


def test_clean_ocr_text_and_shot_summary_tsv():
    entries = [
        {"start_s": 0.0, "end_s": 1.0, "text": "black lioulbit 26 dec เฉลยความจริงเรื่องรีเบต คำเตือนความเสี่ยงสูงมาก"},
        {"start_s": 1.0, "end_s": 2.0, "text": "black lloulbitv 26 dec เฉลยความจริงเรื่องรีเบต คำเตือนความเสี่ยงสูงมาก"},
        {"start_s": 2.0, "end_s": 3.0, "text": "black liouibitv 26 dec พอร์ตแตกเคลมไม่ได้ คำเตือนความเสี่ยงสูงมาก"},
        {"start_s": 3.0, "end_s": 4.0, "text": "black lioulbitx 26 dec พอร์ตแตกเคลมไม่ได้ คำเตือนความเสี่ยงสูงมาก"},
    ]
    cleaned = g1.clean_ocr_text(entries, repeat_ratio=0.6, merge_sim=0.8, fuzzy_tokens=True, shingle_len=12)
    assert len(cleaned) == 2
    assert cleaned[0]["start_s"] == 0.0 and cleaned[0]["end_s"] == 2.0
    assert cleaned[1]["start_s"] == 2.0 and cleaned[1]["end_s"] == 4.0
    assert "black" not in cleaned[0]["text"]
    assert "lioulbit" not in cleaned[0]["text"]
    assert "คำเตือนความเสี่ยงสูงมาก" not in cleaned[0]["text"]
    assert "เฉลยความจริงเรื่องรีเบต" in cleaned[0]["text"]
    assert "พอร์ตแตกเคลมไม่ได้" in cleaned[1]["text"]

    rec = _base_rec(
        "S2", "A_t4", duration_s=4.0,
        measured=["cuts", "text", "sfx_beats"],
        cuts=[2.0],
        text=entries,
        sfx_beats={"beats_s": [0.5, 2.5], "sfx_s": [1.0]},
    )
    ss = g1.render_shot_summary_tsv(rec)
    rows = ss.strip().splitlines()
    assert rows[0] == "shot\tstart\tend\tdur\tdrop_pts\tsfx_n\tbeat_n\tspeech_sample\tocr_sample\ttag"
    assert len(rows) == 3  # header + 2 shots
    assert "\tnot measured\t" in rows[1]
    assert "black" not in rows[1]
    assert "เฉลยความจริงเรื่องรีเบต" in rows[1]
    assert "พอร์ตแตกเคลมไม่ได้" in rows[2]


def test_shot_summary_wire_speech_duration_guard_and_drop_pts():
    rec = _base_rec(
        "S2", "A_t4b", duration_s=10.0,
        measured=["cuts", "text", "sfx_beats"],
        cuts=[4.0],
        text=[{"start_s": 0.0, "end_s": 10.0, "text": "ทดสอบ"}],
        sfx_beats={"beats_s": [1.0], "sfx_s": [2.0]},
    )
    # 1. merge_whisper_transcript wires speech and passes within ±2s
    merged = g1.merge_whisper_transcript(
        rec,
        [{"start_s": 0.5, "end_s": 3.5, "text": "ช่วงแรก"}, {"start_s": 4.5, "end_s": 9.0, "text": "ช่วงสอง"}],
        source_duration_s=10.4,
    )
    g1.validate_record(merged)
    assert "speech" in merged["measured_parts"]
    assert merged["transcript_duration_s"] == 10.4

    # 2. drop_pts calculated from per-second retention curve when provided
    ret = {0: 100.0, 1: 95.0, 2: 90.0, 3: 85.0, 4: 80.0, 5: 75.0, 6: 70.0, 7: 65.0, 8: 62.0, 9: 60.0}
    tsv = g1.render_shot_summary_tsv(merged, retention_by_sec=ret)
    rows = tsv.strip().splitlines()
    assert rows[1].split("\t")[4] == "-15.0"  # sec 0 (100) -> sec 3 (85)
    assert rows[2].split("\t")[4] == "-20.0"  # sec 4 (80) -> sec 9 (60)
    assert "ช่วงแรก" in rows[1] and "ช่วงสอง" in rows[2]

    # 3. duration_match guard fails loudly on > 2.0s mismatch
    with pytest.raises(ValueError, match="duration_match"):
        g1.merge_whisper_transcript(rec, [], source_duration_s=12.5)
    with pytest.raises(ValueError, match="duration_match"):
        g1.render_shot_summary_tsv(merged, expected_duration_s=13.0)
    bad = dict(merged, transcript_duration_s=15.0)
    with pytest.raises(ValueError, match="duration_match"):
        g1.render_shot_summary_tsv(bad)


def test_audio_onsets_and_lufs_uses_vn_flag(monkeypatch, tmp_path: Path):
    seen_cmds = []

    class _R:
        stderr = "Summary:\n  I: -14.4 LUFS\n"
        stdout = b""

    def fake_run(cmd, **kw):
        seen_cmds.append(cmd)
        return _R()

    monkeypatch.setattr(g1.subprocess, "run", fake_run)
    res = g1._audio_onsets_and_lufs(tmp_path / "clip.mp4")
    assert res["loudness_lufs"] == -14.4
    assert seen_cmds and "-vn" in seen_cmds[0] and "-af" in seen_cmds[0]


def test_shot_summary_speech_assigned_by_midpoint_and_flash_fade_tag():
    rec = _base_rec(
        "S2", "A_mid", duration_s=10.0,
        measured=["cuts"],
        cuts=[3.0, 3.3, 6.0],  # S02 = 3.00-3.30 (0.30s -> flash/fade)
    )
    # Segment spans shots 1, 2, 3 (1.0..5.0s); midpoint = 3.0s -> S02? Use 0.5..4.5 (mid=2.5 -> S01) and 3.5..8.5 (mid=6.0 -> S04)
    merged = g1.merge_whisper_transcript(
        rec,
        [
            {"start_s": 0.5, "end_s": 4.5, "text": "ประโยคแรก"},
            {"start_s": 3.5, "end_s": 8.5, "text": "ประโยคหลัง"},
        ],
        source_duration_s=10.0,
    )
    rows = g1.render_shot_summary_tsv(merged).rstrip("\n").splitlines()
    assert len(rows) == 5  # header + 4 shots (no cut merged/deleted)
    r1, r2, r3, r4 = [r.split("\t") for r in rows[1:]]
    assert r1[7] == "ประโยคแรก" and r2[7] == "" and r3[7] == "" and r4[7] == "ประโยคหลัง"
    assert r1[9] == "" and r2[9] == "flash/fade" and r3[9] == "" and r4[9] == ""


@pytest.mark.parametrize("sub_y0,sub_y1", [(0.70, 0.78), (0.18, 0.26)])
def test_detect_subtitle_band_is_data_driven_not_hardcoded(sub_y0: float, sub_y1: float):
    """Same detector locates subtitles whether placed low (0.70-0.78) or high (0.18-0.26),
    ignoring jittery static watermarks, disclaimers, and narrow changing numeric chart ticks."""
    subs = [
        "เฉลยความจริงเรื่องรีเบต",
        "พอร์ตแตกเคลมไม่ได้",
        "กดปุ๊บโบรกหักสเปรดทันที",
        "ได้หรือเสียพาร์ทเนอร์ก็ได้",
        "ทำไมมึงไม่ได้สักบาท",
    ]
    wm_variants = ["BLACK LI0ULBIT", "BLACK LIOULBITV", "BLACK LIOUIBIT", "BLACK LIOULBITX"]
    boxes = []
    # 20 frames at 2 fps (0.0 .. 9.5 s): each subtitle holds for 2.0 s (4 frames).
    for i in range(20):
        t = round(i * 0.5, 3)
        # Static watermark with 1-char OCR jitter near top edge
        boxes.append({"t": t, "box": [0.05, 0.04, 0.35, 0.08], "text": wm_variants[i % len(wm_variants)], "conf": 0.9})
        # Static disclaimer near bottom edge
        boxes.append({"t": t, "box": [0.05, 0.92, 0.95, 0.96], "text": "เนื้อหาเพื่อการศึกษาไม่ใช่คำแนะนำการลงทุน", "conf": 0.9})
        # Fast-changing narrow numeric MT5 chart tick in the middle
        boxes.append({"t": t, "box": [0.80, 0.45, 0.92, 0.49], "text": f"{2518.10 + i * 0.13:.2f}", "conf": 0.9})
        # Real changing Thai subtitle placed at parameterized y band
        boxes.append({"t": t, "box": [0.10, sub_y0, 0.90, sub_y1], "text": subs[i // 4], "conf": 0.95})

    res = g1.detect_subtitle_band(boxes)
    assert res["band"] is not None
    by0, by1 = res["band"]
    sub_mid = 0.5 * (sub_y0 + sub_y1)
    assert by0 <= sub_mid <= by1
    assert [s["text"] for s in res["text"]] == subs
    assert [(s["start_s"], s["end_s"]) for s in res["text"]] == [
        (0.0, 2.0), (2.0, 4.0), (4.0, 6.0), (6.0, 8.0), (8.0, 10.0),
    ]


def test_g1_whisper_winbox_helpers_and_remote_syntax(tmp_path: Path):
    from tools import g1_whisper_winbox as ww
    # Ensure embedded winbox worker compiles cleanly before raising a Run card.
    compile(ww.REMOTE_WORKER, "winbox_worker.py", "exec")
    tsv = tmp_path / "SCRIPT_v2.tsv"
    tsv.write_text("cue\tspoken_th\n1\tสวัสดี 2 ครั้ง\n2\tรีเบตคืนทุกวัน\n", encoding="utf-8")
    ref = ww.load_script_tsv_text(tsv)
    assert "สวัสดี 2 ครั้ง" in ref
    s_on = ww.score_s2_speech(
        {"label": "small_vad_on", "model": "small", "compute_type": "int8", "vad_filter": True,
         "ok": True, "coverage_pct": 25.0, "runtime_min": 1.0,
         "segs": [{"start_s": 0.0, "end_s": 1.0, "text": "สวัสดี สอง ครั้ง"}]},
        ref,
    )
    s_off = ww.score_s2_speech(
        {"label": "small_vad_off", "model": "small", "compute_type": "int8", "vad_filter": False,
         "ok": True, "coverage_pct": 95.0, "runtime_min": 1.5,
         "segs": [{"start_s": 0.0, "end_s": 4.0, "text": "สวัสดี สอง ครั้ง รีเบตคืนทุกวัน"}]},
        ref,
    )
    assert s_off["cer_norm_pct"] == 0.0
    assert s_on["cer_norm_pct"] > s_off["cer_norm_pct"]
    assert ww.pick_best_s2([s_on, s_off])["label"] == "small_vad_off"


def test_g1_ocr_winbox_remote_syntax():
    from tools import g1_ocr_winbox as ow
    compile(ow.REMOTE_WORKER, "ocr_worker.py", "exec")


def test_g1_transnet_winbox_remote_syntax():
    from tools import g1_transnet_winbox as tw
    compile(tw.REMOTE_WORKER, "transnet_worker.py", "exec")
