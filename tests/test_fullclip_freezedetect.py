"""Unit tests for full-clip ffmpeg freezedetect gate (CEO Q-20261226-0113-1107)."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tools import mypasakon_checker, video_preflight
from tools.video_check_common import (
    detect_fullclip_freezes,
    format_freeze_error,
    parse_freezedetect_output,
)


def test_parse_freezedetect_catches_midclip_and_trailing_open_freeze() -> None:
    stderr = (
        "[freezedetect @ 0x1] lavfi.freezedetect.freeze_start: 12.5\n"
        "[freezedetect @ 0x1] lavfi.freezedetect.freeze_duration: 3.25\n"
        "[freezedetect @ 0x1] lavfi.freezedetect.freeze_end: 15.75\n"
        "[freezedetect @ 0x1] lavfi.freezedetect.freeze_start: 20.0\n"
        "[freezedetect @ 0x1] lavfi.freezedetect.freeze_duration: 1.2\n"
        "[freezedetect @ 0x1] lavfi.freezedetect.freeze_end: 21.2\n"
        "[freezedetect @ 0x1] lavfi.freezedetect.freeze_start: 58.0\n"
    )
    freezes = parse_freezedetect_output(stderr, duration_s=60.0, min_duration_s=1.5)
    assert freezes == [
        {"start_s": 12.5, "end_s": 15.75, "duration_s": 3.25},
        {"start_s": 58.0, "end_s": 60.0, "duration_s": 2.0},
    ]
    msg = format_freeze_error(freezes)
    assert "[12.50s..15.75s (3.25s)]" in msg
    assert "[58.00s..60.00s (2.00s)]" in msg


def test_parse_freezedetect_allows_short_holds_under_threshold() -> None:
    stderr = (
        "freeze_start: 5.0\n"
        "freeze_duration: 1.49\n"
        "freeze_end: 6.49\n"
    )
    assert parse_freezedetect_output(stderr, duration_s=30.0, min_duration_s=1.5) == []


def test_detect_fullclip_freezes_cmd_and_fail_closed(tmp_path: Path) -> None:
    vid = tmp_path / "clip.mp4"
    vid.write_bytes(b"fake")
    seen_cmd: list[str] = []

    def ok_runner(cmd: list[str], **_kw: Any) -> Any:
        seen_cmd.extend(cmd)
        return SimpleNamespace(
            returncode=0,
            stderr="lavfi.freezedetect.freeze_start: 10.0\nlavfi.freezedetect.freeze_duration: 2.5\nlavfi.freezedetect.freeze_end: 12.5\n",
            stdout="",
        )

    res = detect_fullclip_freezes(vid, duration_s=40.0, runner=ok_runner)
    assert res == [{"start_s": 10.0, "end_s": 12.5, "duration_s": 2.5}]
    assert "freezedetect=n=-50dB:d=1.5" in seen_cmd
    assert "-an" in seen_cmd

    def fail_runner(_cmd: list[str], **_kw: Any) -> Any:
        return SimpleNamespace(returncode=1, stderr="decoder crash", stdout="")

    with pytest.raises(RuntimeError, match="freezedetect failed"):
        detect_fullclip_freezes(vid, duration_s=40.0, runner=fail_runner)


def test_mypasakon_checker_fails_on_midclip_freeze_and_on_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vid = tmp_path / "render.mp4"
    vid.write_bytes(b"fake")
    brand_dir = tmp_path / "config" / "channels" / "mypasakon"
    brand_dir.mkdir(parents=True)
    (brand_dir / "BRAND_LOCK.json").write_text(
        json.dumps(
            {
                "audio": {"lufs_range": [-18.0, -10.0], "max_true_peak_dbtp": -1.0},
                "fonts": {"forbid_fallback": []},
                "redzone": {
                    "safe_x": [0, 1080],
                    "safe_y_top": 0,
                    "right_rail_block": {"x_min": 900, "y_range": [1000, 1700]},
                    "bottom_block_y": [1600, 1920],
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        mypasakon_checker,
        "ffprobe_media",
        lambda _p: {"has_video": True, "has_audio": True, "width": 1080, "height": 1920, "fps": 30.0, "duration_s": 60.0},
    )
    monkeypatch.setattr(mypasakon_checker, "measure_loudness", lambda _p: (-14.0, -1.5))
    monkeypatch.setattr(mypasakon_checker, "_read_gray_frames", lambda *_a, **_kw: None)

    monkeypatch.setattr(
        mypasakon_checker,
        "detect_fullclip_freezes",
        lambda *_a, **_kw: [{"start_s": 22.0, "end_s": 25.5, "duration_s": 3.5}],
    )
    rep_fail = mypasakon_checker.check_rendered_video(vid, root=tmp_path, make_sheets=False)
    assert rep_fail["ok"] is False
    assert any("fullclip_freeze" in e and "22.00s..25.50s" in e for e in rep_fail["errors"])
    assert rep_fail["fullclip_freezes"] == [{"start_s": 22.0, "end_s": 25.5, "duration_s": 3.5}]

    monkeypatch.setattr(
        mypasakon_checker,
        "detect_fullclip_freezes",
        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("ffmpeg boom")),
    )
    rep_err = mypasakon_checker.check_rendered_video(vid, root=tmp_path, make_sheets=False)
    assert rep_err["ok"] is False
    assert any("fullclip_freeze_error" in e for e in rep_err["errors"])

    monkeypatch.setattr(mypasakon_checker, "detect_fullclip_freezes", lambda *_a, **_kw: [])
    rep_ok = mypasakon_checker.check_rendered_video(vid, root=tmp_path, make_sheets=False)
    assert rep_ok["ok"] is True


def test_video_preflight_flags_fullclip_freeze_on_source_video(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clip = tmp_path / "broll.mp4"
    clip.write_bytes(b"fake")
    spec = {
        "channel": "mypasakon",
        "episode_id": "EP_TEST",
        "title": "Test",
        "master_audio": "voice.wav",
        "sfx_events": [{"t": 0.5, "sfx_path": "sfx/pop.wav"}],
        "beats": [
            {
                "id": "b1",
                "source_type": "broll",
                "source": "broll.mp4",
                "source_range_s": [0.0, 5.0],
                "start_s": 0.0,
                "end_s": 5.0,
            }
        ],
    }
    spec_path = tmp_path / "episode_spec.json"
    spec_path.write_text(json.dumps(spec), encoding="utf-8")

    monkeypatch.setattr(
        video_preflight,
        "ffprobe_media",
        lambda _p: {"has_video": True, "has_audio": False, "width": 1080, "height": 1920, "fps": 30.0, "duration_s": 10.0},
    )
    monkeypatch.setattr(
        video_preflight,
        "detect_fullclip_freezes",
        lambda *_a, **_kw: [{"start_s": 1.0, "end_s": 4.0, "duration_s": 3.0}],
    )
    res_fail = video_preflight.validate_spec(spec_path, root=tmp_path, probe_media=True, verify_hashes=False)
    assert any(e["code"] == "fullclip_freeze" and "1.00s..4.00s" in e["message"] for e in res_fail["errors"])

    res_skip = video_preflight.validate_spec(spec_path, root=tmp_path, probe_media=True, verify_hashes=False, check_freeze=False)
    assert not any(e["code"] == "fullclip_freeze" for e in res_skip["errors"])
