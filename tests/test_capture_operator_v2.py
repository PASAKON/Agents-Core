"""Offline unit tests for tools/capture_operator.py v2 (capture_pack.v2 — CEO #101)."""
from __future__ import annotations

import hashlib
from io import BytesIO
import json
from pathlib import Path
import shutil
import socket
import subprocess

from PIL import Image
import pytest
import yaml

from tools import capture_operator as co


def _make_solid_image(path: Path, size: tuple[int, int] = (360, 640), color=(40, 120, 220)) -> Path:
    img = Image.new("RGB", size, color)
    # Paint a bright contrasting band near bottom so blur/pixelate/black visibly alter pixels.
    for x in range(0, size[0], 10):
        for y in range(int(size[1] * 0.78), int(size[1] * 0.96)):
            c = (255, 255, 255) if (x // 10) % 2 == 0 else (20, 20, 20)
            img.putpixel((x, y), c)
    img.save(path)
    return path


def _make_synthetic_mp4(path: Path, *, with_audio: bool = True, width: int = 360, height: int = 640) -> Path:
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg unavailable")
    cmd = [
        "ffmpeg", "-y",
        "-f", "lavfi", "-i", f"testsrc=duration=0.6:size={width}x{height}:rate=30",
    ]
    if with_audio:
        cmd.extend(["-f", "lavfi", "-i", "sine=frequency=440:duration=0.6"])
    cmd.extend([
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "28",
        "-shortest",
    ])
    if with_audio:
        cmd.extend(["-c:a", "aac", "-b:a", "64k"])
    else:
        cmd.append("-an")
    cmd.append(str(path))
    subprocess.run(cmd, check=True, capture_output=True)
    return path


class _FakeDrive:
    def __init__(self, *, corrupt_name: str | None = None, corrupt_download_id: str | None = None) -> None:
        self.folders: dict[str, dict] = {}
        self.files: dict[str, dict] = {}
        self.blobs: dict[str, bytes] = {}
        self._seq = 0
        self.corrupt_name = corrupt_name
        self.corrupt_download_id = corrupt_download_id
        self.uploaded_names: list[str] = []

    def _next_id(self, prefix: str) -> str:
        self._seq += 1
        return f"{prefix}_{self._seq}"

    def list_children(self, parent_id: str) -> list[dict]:
        return [f for f in self.folders.values() if f["parent_id"] == parent_id]

    def create_folder(self, parent_id: str, name: str) -> str:
        fid = self._next_id("fld")
        self.folders[fid] = {"id": fid, "name": name, "parent_id": parent_id, "mimeType": "application/vnd.google-apps.folder"}
        return fid

    def upload_file(self, local_path: Path, name: str, parent_id: str) -> dict:
        data = Path(local_path).read_bytes()
        fid = self._next_id("file")
        md5 = hashlib.md5(data).hexdigest()
        if self.corrupt_name and name == self.corrupt_name:
            md5 = "0" * 32
        self.blobs[fid] = data
        meta = {"id": fid, "name": name, "parent_id": parent_id, "size": str(len(data)), "md5Checksum": md5}
        self.files[fid] = meta
        self.uploaded_names.append(name)
        return dict(meta)

    def get_file_meta(self, file_id: str) -> dict:
        return dict(self.files[file_id])

    def download_file(self, file_id: str, dest: Path) -> None:
        data = self.blobs[file_id]
        if self.corrupt_download_id and file_id == self.corrupt_download_id:
            data = data + b"CORRUPT"
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        Path(dest).write_bytes(data)


def test_schema_enums_and_credit_pill_hard_rule():
    # Allowed on news_clip & real_photo
    for allowed_type in ("news_clip", "real_photo"):
        item = co.normalize_pack_item({
            "line_id": "L01",
            "sentence": "test",
            "chosen_type": allowed_type,
            "credit_pill": "Reuters",
        })
        assert item["credit_pill"] == "Reuters"

    # Forced to None on all other types
    for blocked_type in ("screen_video", "chart_capture", "logo_icon", "none"):
        item = co.normalize_pack_item({
            "line_id": "L02",
            "sentence": "test",
            "chosen_type": blocked_type,
            "credit_pill": "Should Be Stripped",
        })
        assert item["credit_pill"] is None

    # Default hint is optional; invalid enums fail loudly
    assert co.normalize_pack_item({"line_id": "L03", "chosen_type": "none"})["hint"] == "optional"
    with pytest.raises(ValueError, match="chosen_type"):
        co.normalize_pack_item({"line_id": "L04", "chosen_type": "bogus"})
    with pytest.raises(ValueError, match="hint"):
        co.normalize_pack_item({"line_id": "L05", "chosen_type": "none", "hint": "urgent"})
    with pytest.raises(ValueError, match="md5"):
        co.normalize_pack_item({"line_id": "L06", "chosen_type": "chart_capture", "md5": "not-a-md5"})

    # validate_pack_manifest rejects manually injected credit_pill on chart_capture
    bad_manifest = co.build_pack_manifest(
        episode_id="BL_EP99",
        channel="black_liquidity",
        date_th="2026-12-28",
        items=[{"line_id": "L01", "chosen_type": "chart_capture"}],
    )
    bad_manifest["items"][0]["credit_pill"] = "Forbidden"
    with pytest.raises(ValueError, match="credit_pill"):
        co.validate_pack_manifest(bad_manifest)


def test_source_url_query_stripping_and_allowlist():
    assert co.sanitize_source_url("https://example.com/a?token=secret&symbol=XAUUSD#top") == "https://example.com/a"
    assert (
        co.sanitize_source_url("https://example.com/a?token=secret&symbol=XAUUSD#top", keep_query_keys=["symbol"])
        == "https://example.com/a?symbol=XAUUSD"
    )


def test_pack_local_items_censor_and_contact_sheet(tmp_path):
    img_src = _make_solid_image(tmp_path / "news.png", size=(360, 640))
    chart_src = _make_solid_image(tmp_path / "chart.jpg", size=(360, 640), color=(20, 40, 80))
    vid_src = _make_synthetic_mp4(tmp_path / "clip.mp4", with_audio=False)
    script_file = tmp_path / "script.txt"
    script_file.write_text("L01: ข่าว\nL02: กราฟ\n", encoding="utf-8")

    plan = {
        "episode_id": "BL_EP86",
        "channel": "black_liquidity",
        "date_th": "2026-12-28",
        "items": [
            {
                "line_id": "L01",
                "sentence": "ข่าวด่วนวันนี้",
                "chosen_type": "news_clip",
                "hint": "recommended",
                "local_file": str(img_src),
                "source_url": "https://reuters.example/story?utm_source=x&token=SECRET",
                "source_name": "Reuters",
                "credit_pill": "Reuters",
                "censor_boxes": ["0.05,0.80,0.90,0.14"],
                "censor_notes": "hide bystander",
            },
            {
                "line_id": "L02",
                "sentence": "กราฟทองคำ",
                "chosen_type": "chart_capture",
                "hint": "recommended",
                "local_file": str(chart_src),
                "source_url": "https://tradingview.example/chart",
                "source_name": "TradingView",
                "credit_pill": "MUST BE DROPPED",
            },
            {
                "line_id": "L03",
                "sentence": "หน้าจอสาธิต",
                "chosen_type": "screen_video",
                "hint": "optional",
                "local_file": str(vid_src),
                "source_url": "https://broker.example/app?session=XYZ",
                "source_name": "DemoApp",
                "credit_pill": "ALSO DROPPED",
            },
            {
                "line_id": "L04",
                "sentence": "ประโยคพูดปกติ",
                "chosen_type": "none",
            },
        ],
    }
    plan_path = tmp_path / "plan.yaml"
    plan_path.write_text(yaml.safe_dump(plan, allow_unicode=True, sort_keys=False), encoding="utf-8")
    pack_dir = tmp_path / "pack"

    rc = co.main(["pack", "--plan", str(plan_path), "--out", str(pack_dir), "--script", str(script_file)])
    assert rc == 0

    m_json = pack_dir / "manifest.json"
    m_yaml = pack_dir / "assets_pack.yaml"
    sheet = pack_dir / "pack_contact_sheet.jpg"
    assert m_json.is_file()
    assert m_yaml.is_file()
    assert sheet.is_file()

    manifest = json.loads(m_json.read_text(encoding="utf-8"))
    manifest_yaml = yaml.safe_load(m_yaml.read_text(encoding="utf-8"))
    assert manifest == manifest_yaml
    assert manifest["schema_version"] == "capture_pack.v2"
    assert manifest["script_sha256"] == hashlib.sha256(script_file.read_bytes()).hexdigest()
    assert manifest["drive_folder_id"] is None
    assert manifest["contact_sheet"] == "pack_contact_sheet.jpg"

    by_id = {it["line_id"]: it for it in manifest["items"]}
    assert set(by_id["L01"].keys()) == set(co.PACK_ITEM_KEYS)
    assert by_id["L01"]["credit_pill"] == "Reuters"
    assert by_id["L01"]["censored"] is True
    assert "SECRET" not in (by_id["L01"]["source_url"] or "")
    assert by_id["L01"]["md5"] == co.file_md5(pack_dir / by_id["L01"]["file_path"])
    assert by_id["L01"]["duration_s"] is None

    # Credit pill stripped on non-news/photo types
    assert by_id["L02"]["credit_pill"] is None
    assert by_id["L03"]["credit_pill"] is None
    assert by_id["L03"]["duration_s"] is not None and by_id["L03"]["duration_s"] > 0

    # 'none' item has no media metadata
    assert by_id["L04"]["file_path"] is None
    assert by_id["L04"]["md5"] is None
    assert by_id["L04"]["duration_s"] is None

    # Dry run writes nothing
    dry_dir = tmp_path / "dry_pack"
    assert co.main(["pack", "--plan", str(plan_path), "--out", str(dry_dir), "--dry-run"]) == 0
    assert not dry_dir.exists()


def test_censor_still_normalized_pixel_and_fail_closed(tmp_path):
    src = _make_solid_image(tmp_path / "still.png", size=(360, 640))
    orig_img = Image.open(src).convert("RGB")

    # Normalized blur
    out_norm = tmp_path / "out_norm.png"
    res_norm = co.censor_media_file(
        src, out_norm, [(0.05, 0.80, 0.90, 0.14)], mode="blur", credit_pill="Reuters"
    )
    assert out_norm.is_file()
    assert res_norm["boxes_px"] == [(18, 512, 342, 602)]
    assert Image.open(out_norm).getpixel((100, 540)) != orig_img.getpixel((100, 540))

    # Pixel black mask
    out_px = tmp_path / "out_px.jpg"
    res_px = co.censor_media_file(src, out_px, [(40, 100, 120, 80)], mode="black")
    assert out_px.is_file()
    assert res_px["boxes_px"] == [(40, 100, 160, 180)]
    r, g, b = Image.open(out_px).convert("RGB").getpixel((80, 140))
    assert (r, g, b) < (25, 25, 25)

    # Pixelate mode
    out_pix = tmp_path / "out_pix.png"
    co.censor_media_file(src, out_pix, [(0.0, 0.78, 1.0, 0.18)], mode="pixelate")
    assert out_pix.is_file()

    # Fail-closed on invalid/empty box dimensions
    bad_out = tmp_path / "should_not_exist.png"
    for bad_box in ((0.1, 0.1, 0.0, 0.2), (0.1, 0.1, 0.2, -0.1), (2000, 2000, 100, 100)):
        with pytest.raises(ValueError):
            co.censor_media_file(src, bad_out, [bad_box], mode="blur")
        assert not bad_out.exists()


def test_censor_video_normalized_and_pixel_preserves_fps_and_audio(tmp_path):
    src = _make_synthetic_mp4(tmp_path / "in.mp4", with_audio=True, width=360, height=640)
    out_blur = tmp_path / "out_blur.mp4"
    out_black = tmp_path / "out_black.mp4"

    res1 = co.censor_media_file(src, out_blur, [(0.1, 0.2, 0.5, 0.3)], mode="blur", credit_pill="AFP")
    assert out_blur.is_file()
    assert res1["width"] == 360 and res1["height"] == 640
    assert co._has_audio_stream(out_blur)

    res2 = co.censor_media_file(src, out_black, [(40, 80, 120, 100)], mode="black")
    assert out_black.is_file()
    assert res2["boxes_px"] == [(40, 80, 160, 180)]
    assert co._has_audio_stream(out_black)

    # Confirm 30fps CFR output
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=r_frame_rate", "-of", "csv=p=0", str(out_blur)],
        check=True,
        capture_output=True,
        text=True,
    )
    assert probe.stdout.strip() == "30/1"


def test_censor_cli_updates_pack_and_regenerates_contact_sheet(tmp_path):
    img_src = _make_solid_image(tmp_path / "chart.png", size=(360, 640))
    plan_path = tmp_path / "plan.yaml"
    plan_path.write_text(
        yaml.safe_dump({
            "episode_id": "BL_EP87",
            "channel": "black_liquidity",
            "items": [{
                "line_id": "L01",
                "sentence": "กราฟ",
                "chosen_type": "chart_capture",
                "hint": "recommended",
                "local_file": str(img_src),
            }],
        }, allow_unicode=True),
        encoding="utf-8",
    )
    pack_dir = tmp_path / "pack"
    co.main(["pack", "--plan", str(plan_path), "--out", str(pack_dir)])
    before_md5 = co.load_pack_manifest(pack_dir / "manifest.json")["items"][0]["md5"]
    item_path = pack_dir / "items" / "L01_chart_capture.png"

    rc = co.main([
        "censor",
        "--input", str(item_path),
        "--out", str(item_path),
        "--box", "0.1,0.1,0.4,0.2",
        "--mode", "black",
        "--credit-pill", "MUST BE IGNORED",
        "--pack-dir", str(pack_dir),
        "--line-id", "L01",
        "--notes", "mask account id",
    ])
    assert rc == 0
    m = co.load_pack_manifest(pack_dir / "manifest.json")
    it = m["items"][0]
    assert it["censored"] is True
    assert it["censor_notes"] == "mask account id"
    assert it["credit_pill"] is None
    assert it["md5"] != before_md5
    assert it["md5"] == co.file_md5(item_path)
    assert (pack_dir / "pack_contact_sheet.jpg").is_file()


def test_ssrf_refuses_http_private_loopback_and_link_local(tmp_path):
    def fake_public_dns(host, port, type=0):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    def fake_private_dns(host, port, type=0):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", port))]

    for bad_url in (
        "http://example.com/a.jpg",
        "https://user:pass@example.com/a.jpg",
        "https://127.0.0.1/a.jpg",
        "https://10.0.0.5/a.jpg",
        "https://172.16.0.9/a.jpg",
        "https://192.168.1.10/a.jpg",
        "https://169.254.169.254/latest/meta-data/",
        "https://[::1]/a.jpg",
        "https://[fc00::1]/a.jpg",
        "https://[fe80::1]/a.jpg",
        "https://[::ffff:127.0.0.1]/a.jpg",
    ):
        with pytest.raises(ValueError):
            co.validate_public_https_url(bad_url, resolver=fake_public_dns)

    with pytest.raises(ValueError, match="non-public resolved IP"):
        co.validate_public_https_url("https://evil.example/img.jpg", resolver=fake_private_dns)

    # Valid public HTTPS download via fake opener + image magic-byte check
    buf = BytesIO()
    Image.new("RGB", (64, 64), (10, 200, 10)).save(buf, format="PNG")
    png_bytes = buf.getvalue()

    class _FakeResp:
        def __init__(self, payload: bytes) -> None:
            self._payload = payload

        def read(self, n: int = -1) -> bytes:
            return self._payload if n < 0 else self._payload[:n]

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class _FakeOpener:
        def __init__(self, payload: bytes) -> None:
            self._payload = payload

        def open(self, req, timeout=20.0):
            return _FakeResp(self._payload)

    out_ok = tmp_path / "ok.png"
    co.download_public_image(
        "https://cdn.example/ok.png",
        out_ok,
        resolver=fake_public_dns,
        opener=_FakeOpener(png_bytes),
    )
    assert out_ok.is_file()

    # Non-image payload rejected
    out_bad = tmp_path / "bad.png"
    with pytest.raises(ValueError, match="valid image"):
        co.download_public_image(
            "https://cdn.example/bad.png",
            out_bad,
            resolver=fake_public_dns,
            opener=_FakeOpener(b"<html>not an image</html>"),
        )
    assert not out_bad.exists()


def test_archive_clean_local_and_pull_md5_verification(tmp_path):
    img1 = _make_solid_image(tmp_path / "a.png", size=(200, 200), color=(200, 30, 30))
    img2 = _make_solid_image(tmp_path / "b.png", size=(200, 200), color=(30, 200, 30))
    plan_path = tmp_path / "plan.yaml"
    plan_path.write_text(
        yaml.safe_dump({
            "episode_id": "BL_EP88",
            "channel": "black_liquidity",
            "items": [
                {"line_id": "L01", "sentence": "one", "chosen_type": "real_photo", "local_file": str(img1), "credit_pill": "NASA"},
                {"line_id": "L02", "sentence": "two", "chosen_type": "logo_icon", "local_file": str(img2)},
                {"line_id": "L03", "sentence": "skip", "chosen_type": "none"},
            ],
        }, allow_unicode=True),
        encoding="utf-8",
    )
    pack_dir = tmp_path / "pack"
    co.pack_episode(plan_path, pack_dir)
    l01_local = pack_dir / "items" / "L01_real_photo.png"
    l02_local = pack_dir / "items" / "L02_logo_icon.png"

    # 1. Mismatch on upload MUST fail loudly and keep ALL local files
    bad_drive = _FakeDrive(corrupt_name="L01_real_photo.png")
    with pytest.raises(RuntimeError, match="MD5 mismatch"):
        co.archive_pack(pack_dir, "parent_root", clean_local=True, drive=bad_drive)
    assert l01_local.is_file()
    assert l02_local.is_file()

    # 2. Matching upload with --clean-local removes items/* while keeping manifests & contact sheet
    good_drive = _FakeDrive()
    summary = co.archive_pack(pack_dir, "parent_root", clean_local=True, drive=good_drive)
    assert summary["uploaded_items"] == 2
    assert len(summary["cleaned_local"]) == 2
    assert not l01_local.exists()
    assert not l02_local.exists()
    assert (pack_dir / "manifest.json").is_file()
    assert (pack_dir / "assets_pack.yaml").is_file()
    assert (pack_dir / "pack_contact_sheet.jpg").is_file()
    assert "pack_contact_sheet.jpg" in good_drive.uploaded_names
    assert "manifest.json" in good_drive.uploaded_names
    assert "assets_pack.yaml" in good_drive.uploaded_names

    manifest = co.load_pack_manifest(pack_dir / "manifest.json")
    assert manifest["drive_folder_id"] == summary["drive_folder_id"]
    l01_id = manifest["items"][0]["drive_id"]
    l02_id = manifest["items"][1]["drive_id"]
    assert l01_id and l02_id

    # 3. pull --line-id restores only the selected item and verifies MD5
    dest = tmp_path / "pulled"
    pulled = co.pull_pack(pack_dir / "assets_pack.yaml", dest, line_ids=["L01"], drive=good_drive)
    assert len(pulled) == 1
    assert (dest / "items" / "L01_real_photo.png").is_file()
    assert not (dest / "items" / "L02_logo_icon.png").exists()

    # 4. pull MD5 mismatch unlinks temp/file and raises loudly
    corrupt_pull_drive = _FakeDrive(corrupt_download_id=l02_id)
    corrupt_pull_drive.blobs = dict(good_drive.blobs)
    dest_bad = tmp_path / "pulled_bad"
    with pytest.raises(RuntimeError, match="pulled MD5 mismatch"):
        co.pull_pack(pack_dir / "manifest.json", dest_bad, line_ids=["L02"], drive=corrupt_pull_drive)
    assert not (dest_bad / "items" / "L02_logo_icon.png").exists()
    assert list((dest_bad / "items").glob("*.part")) == []


def test_cookie_banner_js_does_not_click_controls():
    js = co.COOKIE_BANNER_CLEANUP_JS
    assert "#onetrust-banner-sdk" in js
    assert ".qc-cmp2-container" in js
    assert ".click(" not in js
    assert ".submit(" not in js
