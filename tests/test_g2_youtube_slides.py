"""Offline unit tests for YouTube-only 2-stage --slides probe & ROI dHash slide extraction (#205)."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import random
import sys
import types
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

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

    def __init__(self) -> None:
        self.folders: list[tuple[str, str]] = []
        self.uploads: dict[str, dict] = {}
        self.readbacks: list[str] = []
        self.s = types.SimpleNamespace(DRIVE_FILES=self.DRIVE_FILES, api=self._api)

    def mkfolder(self, parent: str, name: str):
        self.folders.append((parent, name))
        return f"folder-{name}", True

    def upload(self, path: Path, name: str, parent: str):
        md5 = hashlib.md5(path.read_bytes()).hexdigest()
        fid = f"fid-{len(self.uploads) + 1}"
        self.uploads[fid] = {
            "id": fid,
            "name": name,
            "parents": [parent],
            "md5Checksum": md5,
        }
        return {"id": fid, "name": name, "md5Checksum": md5}, True

    def upload_stream(self, path: Path, name: str, parent: str):
        return self.upload(path, name, parent)

    def _api(self, url: str, params=None, **kw):
        fid = url.rsplit("/", 1)[-1]
        self.readbacks.append(fid)
        return dict(self.uploads[fid])


def _make_slide_image(path: Path, *, variant: str = "A", pip_color: int = 120) -> Path:
    """Create a synthetic flat-background presentation slide with crisp text-like bars & borders."""
    img = Image.new("RGB", (640, 360), (248, 249, 250))
    draw = ImageDraw.Draw(img)
    if variant == "A":
        # Header bar + left bullets + right chart box
        draw.rectangle((24, 20, 480, 56), fill=(18, 28, 45))
        for y in (84, 118, 152, 186, 220):
            draw.rectangle((36, y, 250, y + 14), fill=(25, 32, 42))
        draw.rectangle((290, 84, 485, 290), outline=(20, 20, 20), width=4)
        for bx, bh in ((312, 60), (352, 110), (392, 155), (432, 95)):
            draw.rectangle((bx, 276 - bh, bx + 24, 276), fill=(30, 85, 160))
    else:
        # Distinct Slide B layout: dark bottom band + wide horizontal bars + right top panel
        draw.rectangle((24, 24, 485, 120), fill=(15, 25, 40))
        draw.rectangle((36, 150, 460, 178), fill=(160, 40, 40))
        draw.rectangle((36, 198, 320, 226), fill=(35, 35, 35))
        draw.rectangle((36, 246, 480, 298), fill=(20, 90, 55))
        for x in range(56, 460, 48):
            draw.line((x, 140, x, 304), fill=(255, 255, 255), width=3)

    # Corner webcam PiP strictly inside bottom-right x: 82%..98%, y: 72%..96%
    draw.rectangle((int(640 * 0.82), int(360 * 0.72), int(640 * 0.98), int(360 * 0.96)), fill=(pip_color, 255 - pip_color, pip_color // 2))
    draw.line((int(640 * 0.84), int(360 * 0.75), int(640 * 0.96), int(360 * 0.94)), fill=(255 - pip_color, pip_color, 20), width=6)
    img.save(path, format="JPEG", quality=92)
    return path


def _make_natural_image(path: Path, *, seed: int = 42) -> Path:
    """Create a synthetic noisy gradient image simulating natural camera / talking-head footage."""
    rng = random.Random(seed)
    w, h = 320, 180
    buf = bytearray(w * h * 3)
    idx = 0
    for y in range(h):
        for x in range(w):
            base_r = (x * 200) // w
            base_g = (y * 190) // h
            base_b = ((x + y) * 140) // (w + h)
            buf[idx] = max(0, min(255, base_r + rng.randint(-45, 45)))
            buf[idx + 1] = max(0, min(255, base_g + rng.randint(-45, 45)))
            buf[idx + 2] = max(0, min(255, base_b + rng.randint(-45, 45)))
            idx += 3
    Image.frombytes("RGB", (w, h), bytes(buf)).save(path, format="JPEG", quality=90)
    return path


def test_is_youtube_url_and_queue_refuses_non_youtube_slides(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(q, "WORK", tmp_path / "work")
    monkeypatch.setattr(gt.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=20 * (1024 ** 3)))

    for yt_url in (
        "https://youtube.com/watch?v=abc123",
        "https://www.youtube.com/watch?v=abc123",
        "https://m.youtube.com/shorts/abc123",
        "https://youtu.be/abc123",
    ):
        assert gt.is_youtube_url(yt_url) is True
        job = q.check({"by": "coo", "url": yt_url, "slides": "auto"})
        assert job["slides"] == "auto"
        cmd = q.command(job)
        assert cmd[-2:] == ["--slides", "auto"]

    # Boolean True normalizes to "auto"
    assert q.check({"by": "coo", "url": "https://youtu.be/abc123", "slides": True})["slides"] == "auto"

    # Non-YouTube hosts fail is_youtube_url
    for bad_url in (
        "",
        "not-a-url",
        "https://www.tiktok.com/@creator/video/123",
        "https://youtube.com.evil.com/watch?v=1",
        "https://user@youtube.com/watch?v=1",
    ):
        assert gt.is_youtube_url(bad_url) is False

    # Queue refuses TikTok URL or local --clip with --slides
    with pytest.raises(ValueError, match="YouTube URLs"):
        q.check({"by": "coo", "url": "https://www.tiktok.com/@creator/video/123", "slides": "auto"})

    clip = tmp_path / "local.mp4"
    clip.write_bytes(b"mp4")
    monkeypatch.setattr(gt, "DEFAULT_CLIP_ROOTS", (tmp_path,))
    monkeypatch.setenv("G2_TRANSCRIBE_CLIP_ROOTS", str(tmp_path))
    with pytest.raises(ValueError, match="YouTube URLs"):
        q.check({"by": "coo", "type": "transcribe", "clip": str(clip), "slides": "auto"})
    with pytest.raises(ValueError, match="YouTube URLs"):
        q.check({"by": "coo", "type": "breakdown", "clip": str(clip), "slides": "force"})

    # Double-layer defense in run_transcribe_job: auto skips cleanly; force raises ValueError
    cfg_p = _write_cfg(tmp_path / "cfg.yaml")
    ffmpeg_calls: list[list[str]] = []

    def fake_grab(url, dl_dir: Path):
        p = dl_dir / "tt.mp4"
        p.write_bytes(b"tt-bytes")
        return {"status": "ok", "via": "yt-dlp", "path": p, "meta": {"duration": 90.0}}

    rest = _FakeRest()
    res = gt.run_transcribe_job(
        url="https://www.tiktok.com/@creator/video/123",
        out_dir=tmp_path / "out_tt",
        name="ttjob",
        config_path=cfg_p,
        grab_fn=fake_grab,
        subs_fn=lambda *a, **kw: None,
        transcribe_fn=lambda *a, **kw: {"ok": True, "duration_s": 90.0, "segs": [{"start_s": 0.0, "end_s": 2.0, "text": "ทดสอบ"}]},
        frame_runner=lambda cmd, **kw: (ffmpeg_calls.append(cmd), types.SimpleNamespace(returncode=0, stdout="", stderr=""))[1],
        rest_mod=rest,
        slides_mode="auto",
        now_utc=dt.datetime(2027, 1, 2, 1, 0, tzinfo=dt.timezone.utc),
    )
    assert res["status"] == "ok"
    assert res["slide_frame_count"] == 0
    assert res["youtube_slides"]["status"] == "skipped_non_youtube"
    assert res["youtube_slides"]["reason"] == "non_youtube_url"
    assert ffmpeg_calls == []

    with pytest.raises(ValueError, match="YouTube URL"):
        gt.run_transcribe_job(
            url="https://www.tiktok.com/@creator/video/123",
            out_dir=tmp_path / "out_tt_force",
            name="ttforce",
            config_path=cfg_p,
            slides_mode="force",
        )


def test_score_slide_like_frame_distinguishes_slides_from_natural_camera(tmp_path: Path):
    yt_cfg = gt.load_visual_triggers_config(ROOT / "config" / "knowledge-visual-triggers.yaml")["youtube_slides"]
    slide_jpg = _make_slide_image(tmp_path / "slide.jpg", variant="A")
    nat_jpg = _make_natural_image(tmp_path / "natural.jpg", seed=7)

    s_score = gt.score_slide_like_frame(slide_jpg, yt_cfg)
    n_score = gt.score_slide_like_frame(nat_jpg, yt_cfg)

    assert s_score["is_slide"] is True
    assert s_score["flat_block_ratio"] >= yt_cfg["probe_min_flat_block_ratio"]
    assert s_score["sharp_edge_ratio"] >= yt_cfg["probe_min_sharp_edge_ratio"]
    assert n_score["is_slide"] is False


def test_roi_dhash_ignores_corner_talking_head_overlay_and_detects_real_slide_change(tmp_path: Path):
    yt_cfg = gt.load_visual_triggers_config(ROOT / "config" / "knowledge-visual-triggers.yaml")["youtube_slides"]
    roi_x = tuple(yt_cfg["dhash_roi_x_frac"])
    roi_y = tuple(yt_cfg["dhash_roi_y_frac"])
    min_hamming = int(yt_cfg["dhash_min_hamming"])

    slide_a1 = _make_slide_image(tmp_path / "a1.jpg", variant="A", pip_color=20)
    slide_a2 = _make_slide_image(tmp_path / "a2.jpg", variant="A", pip_color=240)
    slide_b = _make_slide_image(tmp_path / "b.jpg", variant="B", pip_color=20)

    h_a1 = gt.compute_roi_dhash(slide_a1, roi_x, roi_y)
    h_a2 = gt.compute_roi_dhash(slide_a2, roi_x, roi_y)
    h_b = gt.compute_roi_dhash(slide_b, roi_x, roi_y)

    assert gt.hamming_distance_64(h_a1, h_a2) < min_hamming
    assert gt.hamming_distance_64(h_a1, h_b) >= min_hamming


def test_two_stage_probe_stops_early_when_youtube_video_has_no_slides(tmp_path: Path, monkeypatch):
    cfg_p = _write_cfg(tmp_path / "cfg.yaml")
    monkeypatch.setattr(gt.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=20 * (1024 ** 3)))
    nat_src = _make_natural_image(tmp_path / "nat_src.jpg", seed=99)
    seen_cmds: list[list[str]] = []

    def fake_grab(url, dl_dir: Path):
        p = dl_dir / "yt.mp4"
        p.write_bytes(b"yt-bytes")
        return {"status": "ok", "via": "yt-dlp", "path": p, "meta": {"duration": 120.0}}

    def fake_runner(cmd, **kw):
        seen_cmds.append(list(cmd))
        out_arg = Path(cmd[-1])
        out_arg.parent.mkdir(parents=True, exist_ok=True)
        if "_slide_probe" in str(out_arg):
            out_arg.write_bytes(nat_src.read_bytes())
        else:
            out_arg.write_bytes(b"trigger-frame")
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    rest = _FakeRest()
    out_dir = tmp_path / "out_noslide"
    res = gt.run_transcribe_job(
        url="https://www.youtube.com/watch?v=noslide1",
        out_dir=out_dir,
        name="noslide",
        config_path=cfg_p,
        triggers_config_path=ROOT / "config" / "knowledge-visual-triggers.yaml",
        grab_fn=fake_grab,
        subs_fn=lambda *a, **kw: None,
        transcribe_fn=lambda *a, **kw: {
            "ok": True,
            "duration_s": 120.0,
            "segs": [{"start_s": 10.0, "end_s": 13.0, "text": "ดูภาพนี้"}],
        },
        frame_runner=fake_runner,
        rest_mod=rest,
        slides_mode="auto",
        now_utc=dt.datetime(2027, 1, 2, 1, 0, tzinfo=dt.timezone.utc),
    )
    assert res["status"] == "ok"
    assert res["youtube_slides"]["detected"] is False
    assert res["youtube_slides"]["reason"] == "probe_no_slides"
    assert res["slide_frame_count"] == 0
    assert res["visual_frame_count"] == 2
    assert not any("showinfo" in " ".join(c) for c in seen_cmds)
    assert not (out_dir / "_slide_probe").exists()
    assert not (out_dir / "_slide_cands").exists()


def test_two_stage_extracts_deduped_slides_uploads_drive_md5_and_deletes_mp4(tmp_path: Path, monkeypatch):
    cfg_p = _write_cfg(tmp_path / "cfg.yaml")
    monkeypatch.setattr(gt.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=20 * (1024 ** 3)))

    slide_a1 = _make_slide_image(tmp_path / "sa1.jpg", variant="A", pip_color=15)
    slide_a2 = _make_slide_image(tmp_path / "sa2.jpg", variant="A", pip_color=235)
    cutaway = _make_natural_image(tmp_path / "cut.jpg", seed=123)
    slide_b = _make_slide_image(tmp_path / "sb.jpg", variant="B", pip_color=15)
    mp4_holder: dict[str, Path] = {}

    def fake_grab(url, dl_dir: Path):
        p = dl_dir / "yt_slides.mp4"
        p.write_bytes(b"yt-slide-video-bytes")
        mp4_holder["p"] = p
        return {"status": "ok", "via": "yt-dlp", "path": p, "meta": {"duration": 180.0}}

    def fake_runner(cmd, **kw):
        out_arg = Path(cmd[-1])
        cmd_str = " ".join(cmd)
        if "_slide_probe" in str(out_arg):
            out_arg.parent.mkdir(parents=True, exist_ok=True)
            # 3 slides + 1 natural cutaway -> >= 2 matches triggers Stage 2
            src = cutaway if "probe_03" in out_arg.name else slide_a1
            out_arg.write_bytes(src.read_bytes())
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")
        if "showinfo" in cmd_str and "_slide_cands" in str(out_arg):
            cand_dir = out_arg.parent
            cand_dir.mkdir(parents=True, exist_ok=True)
            seq = [
                (0.0, slide_a1),
                (10.0, slide_a2),   # corner PiP change only -> deduped
                (20.0, cutaway),    # non-slide cutaway -> skipped in auto mode
                (30.0, slide_b),    # distinct Slide B -> kept
                (40.0, slide_a1),   # Slide A repeat within history window -> deduped
            ]
            stderr_lines = []
            for idx, (ts, img_src) in enumerate(seq, start=1):
                (cand_dir / f"cand_{idx:04d}.jpg").write_bytes(img_src.read_bytes())
                stderr_lines.append(f"[Parsed_showinfo_2 @ 0x1] n:{idx-1} pts:{idx*1000} pts_time:{ts:.3f}")
            return types.SimpleNamespace(returncode=0, stdout="", stderr="\n".join(stderr_lines))
        out_arg.parent.mkdir(parents=True, exist_ok=True)
        out_arg.write_bytes(b"fullres-slide-jpeg")
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    rest = _FakeRest()
    out_dir = tmp_path / "out_slides"
    res = gt.run_transcribe_job(
        url="https://www.youtube.com/watch?v=deck123",
        out_dir=out_dir,
        name="deckjob",
        config_path=cfg_p,
        triggers_config_path=ROOT / "config" / "knowledge-visual-triggers.yaml",
        grab_fn=fake_grab,
        subs_fn=lambda *a, **kw: None,
        transcribe_fn=lambda *a, **kw: {
            "ok": True,
            "duration_s": 180.0,
            "segs": [{"start_s": 0.0, "end_s": 3.0, "text": "ยินดีต้อนรับครับ"}],
        },
        frame_runner=fake_runner,
        rest_mod=rest,
        slides_mode="auto",
        now_utc=dt.datetime(2027, 1, 2, 1, 0, tzinfo=dt.timezone.utc),
    )

    assert res["status"] == "ok"
    assert res["slide_frame_count"] == 2
    assert res["youtube_slides"]["detected"] is True
    assert res["youtube_slides"]["skipped_non_slide"] == 1
    assert res["youtube_slides"]["skipped_duplicate"] == 2
    assert not (out_dir / "_slide_probe").exists()
    assert not (out_dir / "_slide_cands").exists()

    uploaded_names = {v["name"] for v in rest.uploads.values()}
    assert "slides_manifest.json" in uploaded_names
    assert "slide_01_0000000ms.jpg" in uploaded_names
    assert "slide_02_0030000ms.jpg" in uploaded_names
    assert len(rest.readbacks) == len(rest.uploads)

    md_text = (out_dir / "transcript.md").read_text(encoding="utf-8")
    assert "## YouTube Slides" in md_text
    assert "slide_01_0000000ms.jpg" in md_text
    assert "slide_02_0030000ms.jpg" in md_text
    assert not mp4_holder["p"].exists()
