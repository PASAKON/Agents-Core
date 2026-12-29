"""Offline unit tests for #124 PR 2: safe local --clip + Zero-LLM visual trigger frames."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import sys
import types
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import g2_queue as q  # noqa: E402
from tools import g2_transcribe as gt  # noqa: E402


def _write_cfg(path: Path, *, drive_folder_id: str = "1723qLGz5wAOTmmpumuLLsp2RVuTQZ3JJ") -> Path:
    path.write_text(
        f'drive_folder_id: "{drive_folder_id}"\n'
        "min_free_gb: 5.0\n"
        "allowed_domains:\n  - youtube.com\n  - youtu.be\n  - tiktok.com\n"
        "whisper_model: turbo\nwhisper_compute_type: int8\nwhisper_language: th\n",
        encoding="utf-8",
    )
    return path


class _FakeRest:
    DRIVE_FILES = "https://drive.test/files"

    def __init__(self):
        self.uploads: dict[str, dict] = {}
        self.folders: list[tuple[str, str]] = []
        self.order: list[str] = []
        self.s = types.SimpleNamespace(DRIVE_FILES=self.DRIVE_FILES, api=self._api)

    def mkfolder(self, parent: str, name: str):
        self.folders.append((parent, name))
        return f"folder-{name}", True

    def upload(self, path: Path, name: str, parent: str):
        self.order.append(name)
        md5 = hashlib.md5(path.read_bytes()).hexdigest()
        fid = f"fid-{len(self.uploads) + 1}"
        self.uploads[fid] = {"id": fid, "name": name, "parents": [parent], "md5Checksum": md5}
        return {"id": fid, "name": name, "md5Checksum": md5}, True

    def upload_stream(self, path: Path, name: str, parent: str):
        return self.upload(path, name, parent)

    def _api(self, url: str, params=None, **kw):
        return dict(self.uploads[url.rsplit("/", 1)[-1]])


def test_visual_triggers_yaml_contract():
    cfg_path = ROOT / "config" / "knowledge-visual-triggers.yaml"
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    assert raw["strong_phrases"] == ["ดูภาพนี้", "ขึ้นภาพ", "ดูกราฟ", "ในรูป"]
    assert raw["weak_words"] == ["อันนี้", "คนนี้", "ตรงนี้"]
    assert raw["frame_offsets_s"] == [0.5, 2.0]
    assert raw["merge_window_s"] == 10.0
    assert raw["max_frames_per_video"] == 6


def test_validate_transcribe_clip_roots_symlinks_and_secrets(tmp_path: Path):
    allowed = tmp_path / "work"
    allowed.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()

    ok_clip = allowed / "demo.mp4"
    ok_clip.write_bytes(b"mp4-bytes")
    assert gt.validate_transcribe_clip(ok_clip, allowed_roots=[allowed]) == ok_clip.resolve()

    # Outside CLIP_ROOTS rejected
    outside_clip = outside / "evil.mp4"
    outside_clip.write_bytes(b"mp4")
    with pytest.raises(ValueError, match="must be under"):
        gt.validate_transcribe_clip(outside_clip, allowed_roots=[allowed])

    # Symlink file pointing outside (or even inside) rejected
    sym_out = allowed / "sym_out.mp4"
    sym_out.symlink_to(outside_clip)
    with pytest.raises(ValueError, match="symlink"):
        gt.validate_transcribe_clip(sym_out, allowed_roots=[allowed])

    sym_in = allowed / "sym_in.mp4"
    sym_in.symlink_to(ok_clip)
    with pytest.raises(ValueError, match="symlink"):
        gt.validate_transcribe_clip(sym_in, allowed_roots=[allowed])

    # Symlink parent directory under allowed root rejected
    sym_dir = allowed / "linked_dir"
    sym_dir.symlink_to(outside)
    with pytest.raises(ValueError, match="symlink"):
        gt.validate_transcribe_clip(sym_dir / "evil.mp4", allowed_roots=[allowed])

    # Secret-like path/name rejected even inside allowed root
    ssh_dir = allowed / ".ssh"
    ssh_dir.mkdir()
    ssh_mp4 = ssh_dir / "fake.mp4"
    ssh_mp4.write_bytes(b"x")
    with pytest.raises(ValueError, match="secret-like"):
        gt.validate_transcribe_clip(ssh_mp4, allowed_roots=[allowed])

    env_mp4 = allowed / ".env.mp4"
    env_mp4.write_bytes(b"x")
    with pytest.raises(ValueError, match="secret-like"):
        gt.validate_transcribe_clip(env_mp4, allowed_roots=[allowed])

    # Non-video extension rejected
    txt_file = allowed / "notes.txt"
    txt_file.write_text("hi", encoding="utf-8")
    with pytest.raises(ValueError, match="unsupported video extension"):
        gt.validate_transcribe_clip(txt_file, allowed_roots=[allowed])


def test_default_clip_roots_include_work_sompong_and_tmp():
    roots = gt.default_clip_roots()
    strs = [str(r) for r in roots]
    assert "/opt/MoonieXHQ/Work" in strs
    assert "/opt/MoonieXHQ/Projects/MoonieX/SomPong/work/media" in strs
    assert len(roots) >= 3


def test_plan_visual_triggers_merge_cap_clamp_and_weak_markers():
    segs = [
        # Weak word only -> 0 frames
        {"start_s": 1.0, "end_s": 2.0, "text": "ดูอันนี้ก่อนนะครับ"},
        # Strong cluster 1 (hits at 10.0 and 18.0 are 8s apart <= 10.0s -> merged!)
        {"start_s": 10.0, "end_s": 12.0, "text": "ลองดูภาพนี้ครับ"},
        {"start_s": 18.0, "end_s": 19.0, "text": "ขึ้นภาพตรงนี้เลย"},
        # Strong cluster 2 (30.0)
        {"start_s": 30.0, "end_s": 32.0, "text": "ดูกราฟนี้ชัดมาก"},
        # Strong cluster 3 (50.0)
        {"start_s": 50.0, "end_s": 52.0, "text": "ในรูปนี้เห็นเลย"},
        # Strong cluster 4 (70.0) -> must be capped at 6 frames total!
        {"start_s": 70.0, "end_s": 72.0, "text": "ดูภาพนี้อีกรอบคนนี้"},
    ]
    plan = gt.plan_visual_triggers(segs, duration_s=71.2)
    assert plan["raw_strong_count"] == 5
    assert len(plan["strong_hits"]) == 4  # 10.0 & 18.0 merged
    assert plan["strong_hits"][0]["merged_timestamps_s"] == [10.0, 18.0]
    assert plan["strong_hits"][0]["matched_phrases"] == ["ดูภาพนี้", "ขึ้นภาพ"]
    assert plan["weak_marker_count"] == 3
    assert all(m["frames_cut"] == 0 for m in plan["weak_markers"])
    assert len(plan["planned_frames"]) == 6
    assert plan["capped"] is True
    assert [f["timestamp_s"] for f in plan["planned_frames"]] == [10.5, 12.0, 30.5, 32.0, 50.5, 52.0]

    # Clamp to video duration when offset goes past end
    short_plan = gt.plan_visual_triggers(
        [{"start_s": 2.0, "end_s": 2.8, "text": "ดูกราฟ"}],
        duration_s=3.0,
    )
    assert [f["timestamp_s"] for f in short_plan["planned_frames"]] == [2.5, 2.95]


def test_frames_extracted_hevc_safe_before_drive_upload_and_delete(tmp_path: Path, monkeypatch):
    cfg_p = _write_cfg(tmp_path / "cfg.yaml")
    monkeypatch.setattr(gt.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=20 * (1024 ** 3)))

    events: list[str] = []
    ffmpeg_cmds: list[list[str]] = []

    def fake_grab(url, dl_dir: Path):
        p = dl_dir / "vid.mp4"
        p.write_bytes(b"video-data")
        return {"status": "ok", "via": "yt-dlp", "path": p, "meta": {"duration": 20.0}}

    def fake_ffmpeg(cmd, **kw):
        ffmpeg_cmds.append(list(cmd))
        out_jpg = Path(cmd[-1])
        out_jpg.write_bytes(b"jpg-bytes")
        events.append(f"frame:{out_jpg.name}")
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    class _OrderRest(_FakeRest):
        def upload(self, path: Path, name: str, parent: str):
            events.append(f"upload:{name}")
            return super().upload(path, name, parent)

    rest = _OrderRest()
    res = gt.run_transcribe_job(
        url="https://youtu.be/abc123",
        out_dir=tmp_path / "out_url",
        name="framedemo",
        config_path=cfg_p,
        grab_fn=fake_grab,
        subs_fn=lambda *a, **kw: None,
        transcribe_fn=lambda v, dst, **kw: {
            "ok": True,
            "duration_s": 20.0,
            "segs": [
                {"start_s": 2.0, "end_s": 4.0, "text": "ดูภาพนี้ครับ"},
                {"start_s": 5.0, "end_s": 6.0, "text": "คนนี้เก่งมาก"},
            ],
        },
        frame_runner=fake_ffmpeg,
        rest_mod=rest,
        now_utc=dt.datetime(2026, 12, 29, 10, 0, tzinfo=dt.timezone.utc),
    )

    assert res["status"] == "ok"
    assert res["visual_frame_count"] == 2
    assert res["weak_marker_count"] == 1
    assert res["deleted_mp4"] is not None
    assert not Path(res["deleted_mp4"]).exists()
    assert len(ffmpeg_cmds) == 2
    for cmd in ffmpeg_cmds:
        assert cmd[0] == "ffmpeg"
        assert "-threads" in cmd and cmd[cmd.index("-threads") + 1] == "1"

    # Every frame MUST be cut BEFORE Drive uploads begin
    first_upload_idx = next(i for i, e in enumerate(events) if e.startswith("upload:"))
    frame_idxs = [i for i, e in enumerate(events) if e.startswith("frame:")]
    assert len(frame_idxs) == 2 and all(i < first_upload_idx for i in frame_idxs)
    assert "frames_manifest.json" in rest.order
    assert any(name.endswith(".jpg") for name in rest.order)
    assert "## Visual Triggers" in (tmp_path / "out_url" / "transcript.md").read_text(encoding="utf-8")


def test_local_clip_transcribe_keeps_source_file_and_queue_routes_clip(tmp_path: Path, monkeypatch):
    allowed = tmp_path / "work"
    allowed.mkdir()
    clip = allowed / "meeting_01.mp4"
    clip.write_bytes(b"local-clip-bytes")
    cfg_p = _write_cfg(tmp_path / "cfg.yaml")
    monkeypatch.setattr(gt.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=20 * (1024 ** 3)))

    def fake_ffmpeg(cmd, **kw):
        Path(cmd[-1]).write_bytes(b"frame")
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    rest = _FakeRest()
    res = gt.run_transcribe_job(
        clip=clip,
        out_dir=tmp_path / "out_clip",
        name="meeting_01",
        config_path=cfg_p,
        allowed_clip_roots=[allowed],
        transcribe_fn=lambda v, dst, **kw: {
            "ok": True,
            "duration_s": 15.0,
            "segs": [{"start_s": 1.0, "end_s": 3.0, "text": "ดูกราฟนี้"}],
        },
        frame_runner=fake_ffmpeg,
        rest_mod=rest,
        now_utc=dt.datetime(2026, 12, 29, 10, 0, tzinfo=dt.timezone.utc),
    )
    assert res["input_mode"] == "clip"
    assert res["deleted_mp4"] is None
    assert clip.is_file()  # never delete caller's local source file
    assert res["visual_frame_count"] == 2

    # Queue accepts --clip strictly inside CLIP_ROOTS and rejects outside or --url + --clip
    monkeypatch.setenv("G2_TRANSCRIBE_CLIP_ROOTS", str(allowed))
    monkeypatch.setattr(q, "WORK", tmp_path / "qwork")
    checked = q.check({"type": "transcribe", "by": "coo", "clip": str(clip)})
    assert checked["clip"] == str(clip.resolve())
    cmd = q.command(checked)
    assert "--clip" in cmd and str(clip.resolve()) in cmd
    with pytest.raises(ValueError, match="not both"):
        q.check({"type": "transcribe", "by": "coo", "clip": str(clip), "url": "https://youtu.be/abc"})
    with pytest.raises(ValueError, match="require --url or --clip"):
        q.check({"type": "transcribe", "by": "coo"})
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"bad")
    with pytest.raises(ValueError, match="must be under"):
        q.check({"type": "transcribe", "by": "coo", "clip": str(outside)})
