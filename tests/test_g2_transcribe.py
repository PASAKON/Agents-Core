"""Offline unit tests for tools/g2_transcribe.py and transcribe jobs in tools/g2_queue.py."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import g2_queue as q  # noqa: E402
from tools import g2_transcribe as gt  # noqa: E402


def _write_cfg(path: Path, *, drive_folder_id: str = "1723qLGz5wAOTmmpumuLLsp2RVuTQZ3JJ", min_free_gb: float = 5.0) -> Path:
    path.write_text(
        f'drive_folder_id: "{drive_folder_id}"\n'
        f"min_free_gb: {min_free_gb}\n"
        "allowed_domains:\n  - youtube.com\n  - youtu.be\n  - tiktok.com\n"
        "whisper_model: turbo\nwhisper_compute_type: int8\nwhisper_language: th\n",
        encoding="utf-8",
    )
    return path


class _FakeRest:
    DRIVE_FILES = "https://drive.test/files"

    def __init__(self, *, mismatch: bool = False, bad_parent: bool = False, mismatch_name: str = ""):
        self.mismatch = mismatch
        self.bad_parent = bad_parent
        self.mismatch_name = mismatch_name
        self.folders: list[tuple[str, str]] = []
        self.uploads: dict[str, dict] = {}
        self.readbacks: list[str] = []
        self.stream_calls: list[str] = []
        self.s = types.SimpleNamespace(DRIVE_FILES=self.DRIVE_FILES, api=self._api)

    def mkfolder(self, parent: str, name: str):
        self.folders.append((parent, name))
        return f"folder-{name}", True

    def upload(self, path: Path, name: str, parent: str):
        md5 = hashlib.md5(path.read_bytes()).hexdigest()
        fid = f"fid-{len(self.uploads) + 1}"
        bad = self.mismatch and (not self.mismatch_name or self.mismatch_name == name)
        self.uploads[fid] = {
            "id": fid,
            "name": name,
            "parents": ["wrong-parent"] if self.bad_parent else [parent],
            "md5Checksum": "0000bad" if bad else md5,
        }
        return {"id": fid, "name": name, "md5Checksum": md5}, True

    def upload_stream(self, path: Path, name: str, parent: str):
        self.stream_calls.append(name)
        return self.upload(path, name, parent)

    def _api(self, url: str, params=None, **kw):
        fid = url.rsplit("/", 1)[-1]
        self.readbacks.append(fid)
        return dict(self.uploads[fid])


@pytest.mark.parametrize(
    "good_url",
    [
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        "https://youtu.be/dQw4w9WgXcQ",
        "https://m.youtube.com/shorts/abc123",
        "https://www.tiktok.com/@user/video/7123456789",
        "https://vm.tiktok.com/ZM12345/",
        "https://vt.tiktok.com/ZS12345/",
    ],
)
def test_url_allowlist_accepts_youtube_and_tiktok(good_url: str):
    assert gt.validate_transcribe_url(good_url) == good_url


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "http://www.youtube.com/watch?v=abc",
        "file:///etc/passwd",
        "https://evil.com/watch?v=abc",
        "https://youtube.com.evil.com/watch?v=abc",
        "https://youtube.com@evil.com/watch?v=abc",
        "https://127.0.0.1/watch?v=abc",
        "https://www.youtube.com/",
        "https://www.tiktok.com/foo bar",
    ],
)
def test_url_allowlist_rejects_disallowed_urls(bad_url: str):
    with pytest.raises(ValueError):
        gt.validate_transcribe_url(bad_url)


def test_sompong_non_root_enqueue_only_and_no_caller_path(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(q, "WORK", tmp_path / "work")
    # Enqueue as coo (sompong) succeeds with URL and zero Drive token access
    assert q.main(["add", "--by", "coo", "--url", "https://www.youtube.com/watch?v=abc123"]) == 0
    inbox = sorted((q.WORK / "queue" / "inbox").glob("*.json"))
    assert len(inbox) == 1
    job = json.loads(inbox[0].read_text(encoding="utf-8"))
    assert job["type"] == "transcribe" and job["by"] == "coo"
    assert "clip" not in job
    cmd = q.command(q.check(job))
    assert "g2_transcribe.py" in cmd[1] and "--url" in cmd

    # Caller cannot pass local file path on a transcribe job
    clip = tmp_path / "x.mp4"
    clip.write_bytes(b"mp4")
    assert q.main(["add", "--by", "coo", "--url", "https://youtu.be/abc123", "--clip", str(clip)]) == 2
    with pytest.raises(ValueError):
        q.check({"type": "transcribe", "by": "coo", "clip": str(clip), "url": "https://youtu.be/abc123"})
    with pytest.raises(ValueError):
        q.check({"type": "transcribe", "by": "coo", "url": "https://evil.example/v.mp4"})

    # Ensure queue module never imports Drive REST helpers or OAuth tokens at enqueue time
    src = (ROOT / "tools" / "g2_queue.py").read_text(encoding="utf-8")
    assert "ilag_rest" not in src and "GOOGLE_OAUTH" not in src and "ilag_sync" not in src


def test_low_disk_refuses_download(tmp_path: Path, monkeypatch):
    cfg_p = _write_cfg(tmp_path / "cfg.yaml", min_free_gb=5.0)
    monkeypatch.setattr(gt.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=int(4.2 * (1024 ** 3))))
    called = []
    with pytest.raises(RuntimeError, match="insufficient disk space"):
        gt.run_transcribe_job(
            url="https://youtu.be/abc123",
            out_dir=tmp_path / "out",
            name="lowdisk",
            config_path=cfg_p,
            grab_fn=lambda *a: called.append(a),
        )
    assert called == []


def test_empty_drive_folder_id_stops_before_upload_and_keeps_mp4(tmp_path: Path, monkeypatch):
    cfg_p = _write_cfg(tmp_path / "cfg.yaml", drive_folder_id="")
    monkeypatch.setattr(gt.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=20 * (1024 ** 3)))
    mp4_holder = {}

    def fake_grab(url, dl_dir: Path):
        p = dl_dir / "vid.mp4"
        p.write_bytes(b"fake-video-bytes")
        mp4_holder["p"] = p
        return {"status": "ok", "via": "yt-dlp", "path": p, "uploader": "tester", "caption": "cap", "meta": {"upload_date": "20261228", "duration": 12.0}}

    rest = _FakeRest()
    with pytest.raises(RuntimeError, match="drive_folder_id is empty"):
        gt.run_transcribe_job(
            url="https://youtu.be/abc123",
            out_dir=tmp_path / "out",
            name="emptyid",
            config_path=cfg_p,
            grab_fn=fake_grab,
            subs_fn=lambda *a, **kw: None,
            transcribe_fn=lambda v, dst, **kw: {"ok": True, "duration_s": 12.0, "segs": [{"start_s": 0.0, "end_s": 2.0, "text": "ทดสอบ"}]},
            rest_mod=rest,
        )
    assert rest.folders == [] and rest.uploads == {}
    assert mp4_holder["p"].is_file()


def test_md5_mismatch_keeps_mp4_and_fails(tmp_path: Path, monkeypatch):
    cfg_p = _write_cfg(tmp_path / "cfg.yaml")
    monkeypatch.setattr(gt.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=20 * (1024 ** 3)))
    mp4_holder = {}

    def fake_grab(url, dl_dir: Path):
        p = dl_dir / "vid.mp4"
        p.write_bytes(b"keep-me-on-mismatch")
        mp4_holder["p"] = p
        return {"status": "ok", "via": "yt-dlp", "path": p, "uploader": "u", "caption": "c", "meta": {"upload_date": "20261228", "duration": 5.0}}

    rest = _FakeRest(mismatch=True)
    with pytest.raises(RuntimeError, match="MD5 mismatch"):
        gt.run_transcribe_job(
            url="https://www.tiktok.com/@u/video/123",
            out_dir=tmp_path / "out",
            name="badmd5",
            config_path=cfg_p,
            grab_fn=fake_grab,
            subs_fn=lambda *a, **kw: None,
            transcribe_fn=lambda v, dst, **kw: {"ok": True, "duration_s": 5.0, "segs": [{"start_s": 0.0, "end_s": 1.0, "text": "สวัสดี"}]},
            rest_mod=rest,
            now_utc=dt.datetime(2026, 12, 28, 1, 0, tzinfo=dt.timezone.utc),
        )
    assert mp4_holder["p"].is_file()
    assert rest.readbacks  # read back by file id before failing

    # MD5 mismatch specifically on the mp4 keeps mp4 on disk and fails
    rest_mp4 = _FakeRest(mismatch=True, mismatch_name="vid.mp4")
    with pytest.raises(RuntimeError, match="MD5 mismatch"):
        gt.run_transcribe_job(
            url="https://www.tiktok.com/@u/video/123",
            out_dir=tmp_path / "out",
            name="badmp4",
            config_path=cfg_p,
            grab_fn=fake_grab,
            subs_fn=lambda *a, **kw: None,
            transcribe_fn=lambda v, dst, **kw: {"ok": True, "duration_s": 5.0, "segs": [{"start_s": 0.0, "end_s": 1.0, "text": "สวัสดี"}]},
            rest_mod=rest_mp4,
            now_utc=dt.datetime(2026, 12, 28, 1, 0, tzinfo=dt.timezone.utc),
        )
    assert mp4_holder["p"].is_file()
    assert rest_mp4.stream_calls == ["vid.mp4"]

    # Parent mismatch also refuses deletion
    rest_bp = _FakeRest(bad_parent=True)
    with pytest.raises(RuntimeError, match="Parent mismatch"):
        gt.run_transcribe_job(
            url="https://www.tiktok.com/@u/video/123",
            out_dir=tmp_path / "out",
            name="badparent",
            config_path=cfg_p,
            grab_fn=fake_grab,
            subs_fn=lambda *a, **kw: None,
            transcribe_fn=lambda v, dst, **kw: {"ok": True, "duration_s": 5.0, "segs": [{"start_s": 0.0, "end_s": 1.0, "text": "สวัสดี"}]},
            rest_mod=rest_bp,
            now_utc=dt.datetime(2026, 12, 28, 1, 0, tzinfo=dt.timezone.utc),
        )
    assert mp4_holder["p"].is_file()


def test_md5_match_uploads_monthly_folder_verifies_by_id_and_deletes_only_job_mp4(tmp_path: Path, monkeypatch):
    cfg_p = _write_cfg(tmp_path / "cfg.yaml")
    monkeypatch.setattr(gt.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=20 * (1024 ** 3)))
    sibling = tmp_path / "other_keep.mp4"
    sibling.write_bytes(b"do-not-delete")
    mp4_holder = {}

    def fake_grab(url, dl_dir: Path):
        p = dl_dir / "vid.mp4"
        p.write_bytes(b"job-video-bytes")
        mp4_holder["p"] = p
        return {"status": "ok", "via": "yt-dlp", "path": p, "uploader": "alice", "caption": "demo", "meta": {"upload_date": "20261228", "duration": 10.5}}

    rest = _FakeRest(mismatch=False)
    res = gt.run_transcribe_job(
        url="https://www.youtube.com/watch?v=xyz789",
        out_dir=tmp_path / "out",
        name="okjob",
        config_path=cfg_p,
        grab_fn=fake_grab,
        subs_fn=lambda *a, **kw: None,
        transcribe_fn=lambda v, dst, **kw: {"ok": True, "duration_s": 10.5, "segs": [{"start_s": 0.0, "end_s": 3.0, "text": "สวัสดีครับ"}]},
        rest_mod=rest,
        now_utc=dt.datetime(2026, 12, 28, 1, 0, tzinfo=dt.timezone.utc),
    )
    assert res["status"] == "ok" and res["source"] == "whisper"
    assert rest.folders == [
        ("1723qLGz5wAOTmmpumuLLsp2RVuTQZ3JJ", "2026-12"),
        ("folder-2026-12", "2026-12-28_okjob"),
    ]
    assert rest.stream_calls == ["vid.mp4"]
    assert len(rest.uploads) == 4 and len(rest.readbacks) == 4
    uploaded_names = {v["name"] for v in rest.uploads.values()}
    assert uploaded_names == {"vid.mp4", "transcript.md", "transcript.json", "meta.json"}
    assert not mp4_holder["p"].exists()
    assert sibling.is_file()
    meta = json.loads((tmp_path / "out" / "meta.json").read_text(encoding="utf-8"))
    assert meta["source"] == "whisper"
    assert meta["uploader"] == "alice" and meta["caption"] == "demo" and meta["upload_date"] == "20261228" and meta["duration_s"] == 10.5
    assert "สวัสดีครับ" in (tmp_path / "out" / "transcript.md").read_text(encoding="utf-8")


def test_platform_subs_first_skips_whisper_and_parses_vtt(tmp_path: Path, monkeypatch):
    # 1. VTT parser handles HH:MM:SS.mmm (YouTube) and MM:SS.mmm (TikTok), tags, and duplicate lines
    vtt = (
        "WEBVTT\n\n"
        "00:00.500 --> 00:02.000\n<c>บรรทัดแรก</c>\n\n"
        "00:00:02.000 --> 00:00:04.500\nบรรทัดแรก\n\n"
        "00:00:04.500 --> 00:00:07.000\nบรรทัดสอง\n"
    )
    segs = gt.parse_vtt(vtt)
    assert len(segs) == 2
    assert segs[0] == {"start_s": 0.5, "end_s": 2.0, "text": "บรรทัดแรก"}
    assert segs[1] == {"start_s": 4.5, "end_s": 7.0, "text": "บรรทัดสอง"}

    # 2. When platform_subs hits, Whisper MUST NOT run; meta.json records source=platform_subs; .vtt uploaded
    cfg_p = _write_cfg(tmp_path / "cfg.yaml")
    monkeypatch.setattr(gt.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=20 * (1024 ** 3)))
    mp4_holder = {}
    whisper_called = []

    def fake_grab(url, dl_dir: Path):
        p = dl_dir / "tt.mp4"
        p.write_bytes(b"tt-bytes")
        mp4_holder["p"] = p
        return {"status": "ok", "via": "yt-dlp", "path": p, "uploader": "creator", "caption": "tt cap", "meta": {"upload_date": "20261228", "duration": 164.0}}

    def fake_subs(url, sub_dir: Path, **kw):
        sub_dir.mkdir(parents=True, exist_ok=True)
        vp = sub_dir / "7721.tha-TH.vtt"
        vp.write_text(vtt, encoding="utf-8")
        return {"source": "platform_subs", "sub_kind": "manual", "sub_lang": "tha-TH", "vtt_path": vp, "segs": segs}

    rest = _FakeRest(mismatch=False)
    res = gt.run_transcribe_job(
        url="https://www.tiktok.com/@creator/video/7721",
        out_dir=tmp_path / "out_sub",
        name="subjob",
        config_path=cfg_p,
        grab_fn=fake_grab,
        subs_fn=fake_subs,
        transcribe_fn=lambda *a, **kw: whisper_called.append(a),
        rest_mod=rest,
        now_utc=dt.datetime(2026, 12, 28, 1, 0, tzinfo=dt.timezone.utc),
    )
    assert whisper_called == []
    assert res["source"] == "platform_subs"
    assert not mp4_holder["p"].exists()
    assert rest.stream_calls == ["tt.mp4"]
    assert len(rest.uploads) == 5 and len(rest.readbacks) == 5
    assert {v["name"] for v in rest.uploads.values()} == {"tt.mp4", "transcript.md", "transcript.json", "meta.json", "7721.tha-TH.vtt"}
    meta = json.loads((tmp_path / "out_sub" / "meta.json").read_text(encoding="utf-8"))
    assert meta["source"] == "platform_subs" and meta["sub_lang"] == "tha-TH" and meta["sub_kind"] == "manual"
    assert meta["model"] is None
    tx = json.loads((tmp_path / "out_sub" / "transcript.json").read_text(encoding="utf-8"))
    assert tx["source"] == "platform_subs" and len(tx["segs"]) == 2
    assert "platform_subs" in (tmp_path / "out_sub" / "transcript.md").read_text(encoding="utf-8")


def test_fetch_platform_subs_uses_no_update_and_restrict_filenames(tmp_path: Path):
    seen_cmds = []

    def fake_run(cmd, **kw):
        seen_cmds.append(cmd)
        return types.SimpleNamespace(returncode=1, stdout="", stderr="")

    res = gt.fetch_platform_subs("https://www.tiktok.com/@u/video/1", tmp_path / "subs", runner=fake_run)
    assert res is None
    assert len(seen_cmds) == 2
    for cmd in seen_cmds:
        assert "--no-update" in cmd
        assert "--restrict-filenames" in cmd
    assert "--write-subs" in seen_cmds[0]
    assert "--write-auto-subs" in seen_cmds[1]


def test_org_pipes_and_systemd_units_present():
    import configparser
    import yaml

    data = yaml.safe_load((ROOT / "config" / "org-pipes.yaml").read_text(encoding="utf-8"))
    ids = {p["id"] for p in data.get("pipes") or []}
    assert "cto-video-transcribe" in ids

    svc = configparser.ConfigParser(interpolation=None, strict=False)
    svc.optionxform = str  # type: ignore[assignment]
    svc.read_string((ROOT / "deploy" / "systemd" / "org-g2-queue.service").read_text(encoding="utf-8"))
    assert svc["Service"]["Type"] == "oneshot"
    assert "g2_queue.py run" in svc["Service"]["ExecStart"]

    tmr = configparser.ConfigParser(interpolation=None, strict=False)
    tmr.optionxform = str  # type: ignore[assignment]
    tmr.read_string((ROOT / "deploy" / "systemd" / "org-g2-queue.timer").read_text(encoding="utf-8"))
    assert tmr["Timer"]["OnCalendar"] == "*-*-* *:0/2:12"
    assert tmr["Timer"]["RandomizedDelaySec"] == "20s"
    assert tmr["Timer"]["Persistent"] == "true"
    assert (ROOT / "scripts" / "install-g2-queue.sh").is_file()
