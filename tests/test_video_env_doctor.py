"""Unit tests for tools/video_env_doctor.py."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tools import video_env_doctor as doc


def test_pick_encoder_deterministic_forces_libx264():
    assert doc.pick_encoder("mac", ["libx264", "h264_videotoolbox"], deterministic=True) == "libx264"
    assert doc.pick_encoder("mac", ["libx264", "h264_videotoolbox"], deterministic=False) == "h264_videotoolbox"
    assert doc.pick_encoder("winbox", ["libx264", "h264_nvenc"], deterministic=False) == "h264_nvenc"
    assert doc.pick_encoder("contabo", ["libx264"], deterministic=False) == "libx264"
    assert doc.pick_encoder("mac", ["h264_videotoolbox"], deterministic=True) is None


def test_check_fonts_detects_missing_and_sha_mismatch(tmp_path: Path):
    font = tmp_path / "Kanit-Bold.ttf"
    font.write_bytes(b"fake-font-bytes")
    lock = tmp_path / "fonts.lock.json"
    lock.write_text(json.dumps({
        "channels": {
            "mypasakon": [
                {"family": "Kanit", "weight": 700, "path": "Kanit-Bold.ttf", "sha256": "0" * 64},
                {"family": "Sacramento", "weight": 400, "path": "Sacramento-Regular.ttf", "status": "mac_pending_copy", "sha256": None},
            ]
        }
    }), encoding="utf-8")
    res = doc.check_fonts("mypasakon", tmp_path, lock_path=lock)
    assert res["ok"] is False
    reasons = [x["reason"] for x in res["found"]["issues"]]
    assert any("sha256 mismatch" in r for r in reasons)
    assert any("missing" in r for r in reasons)

    # Matching hash passes
    real_sha = doc.sha256_file(font)
    lock.write_text(json.dumps({
        "channels": {
            "mypasakon": [
                {"family": "Kanit", "weight": 700, "path": "Kanit-Bold.ttf", "sha256": real_sha},
            ]
        }
    }), encoding="utf-8")
    assert doc.check_fonts("mypasakon", tmp_path, lock_path=lock)["ok"] is True


def test_run_doctor_bl_checks_repo_woff2_fonts():
    res = doc.run_doctor("black_liquidity", root=ROOT, check_disk_flag=False)
    fonts_chk = next(c for c in res["checks"] if c["name"] == "fonts_lock")
    assert fonts_chk["ok"] is True
    assert fonts_chk["found"]["ok_count"] >= 3
