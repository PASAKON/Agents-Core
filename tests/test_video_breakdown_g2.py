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
    assert sum_own["pass_3d_1k"] is True and sum_own["hold_3s"] == 55.0 and sum_own["drop_3s_to_5s"] == 7.0
    assert sum_own["top_3_drop_seconds"][0]["t_s"] in (1, 2)


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="ffmpeg required")
def test_pipeline_resumable_and_loud_failures(tmp_path: Path):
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
    assert cmd[0] == "flock" and cmd[1] == "/tmp/g2-heavy.lock"
    assert "systemd-run" in cmd and "MemoryMax=2500M" in cmd and "MemorySwapMax=0" in cmd
    assert "nice" in cmd and "-n" in cmd and "15" in cmd

    # Missing venv fails loudly
    with pytest.raises(RuntimeError, match="local venv missing"):
        g2._run_local_worker("cuts", tmp_path / "x.mp4", tmp_path / "o.json", venv_py=tmp_path / "no_venv")
