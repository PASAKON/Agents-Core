"""Unit tests for `tools/yt_jadetally.py` (@JadeTally Hybrid YouTube API CLI)."""
from __future__ import annotations

import io
import json
from pathlib import Path
import urllib.error

import pytest

from tools import yt_jadetally as yt


def test_title_and_description_sanitizer_arrows_brackets_and_limits():
    # '->' becomes '→', '<-' becomes '←', raw '<' and '>' stripped cleanly
    t = yt.sanitize_youtube_title("ลูกคิดประเมินฟ้า EP.03 -> ศึกชี้ชะตา <4K> <- ตอนจบ")
    assert t == "ลูกคิดประเมินฟ้า EP.03 → ศึกชี้ชะตา 4K ← ตอนจบ"
    assert "<" not in t and ">" not in t

    # >100 chars rejected by default, truncated cleanly when truncate=True
    long_title = "【🔥รวมตอน】" + ("ก" * 98)
    assert len(long_title) > 100
    with pytest.raises(yt.MetadataValidationError, match="max 100"):
        yt.sanitize_youtube_title(long_title, lang="th")
    trimmed = yt.sanitize_youtube_title(long_title, lang="th", truncate=True)
    assert len(trimmed) <= 100 and trimmed.endswith("…")

    # Description preserves newlines, converts '->', strips '<' / '>'
    d = yt.sanitize_youtube_description("ตอนที่ 1 -> ตอนที่ 2\nกดติดตาม <JadeTally>")
    assert d == "ตอนที่ 1 → ตอนที่ 2\nกดติดตาม JadeTally"


def test_build_video_insert_metadata_6_languages_and_synthetic_media():
    locs = {
        "en": {"title": "Jade Tally S2 EP01 -> Awakening <4K>", "description": "Watch EP01 -> EP02"},
        "vi": {"title": "Bàn Tính Định Thiên S2 Tập 1 -> Thức Tỉnh", "description": "Xem trọn bộ"},
        "zh-TW": {"title": "算天珠 第二季 第01集 -> 覺醒", "description": "全集連載"},
        "zh-CN": {"title": "算天珠 第二季 第01集 -> 觉醒", "description": "全集连载"},
        "es": {"title": "Jade Tally T2 EP01 -> El Despertar", "description": "Serie completa"},
    }
    meta = yt.build_video_insert_metadata(
        title="ลูกคิดประเมินฟ้า ซีซั่น 2 EP.01 -> จุดเริ่มต้น <พากย์ไทย>",
        description="ดูตอนต่อไป -> กดซับสไครบ์",
        tags=["Jade Tally", "ลูกคิดประเมินฟ้า", "<3D>", "jade tally"],
        privacy="unlisted",
        contains_synthetic_media=True,
        localizations_raw=locs,
    )
    assert meta["status"]["containsSyntheticMedia"] is True
    assert meta["status"]["selfDeclaredMadeForKids"] is False
    assert meta["status"]["privacyStatus"] == "unlisted"
    assert meta["snippet"]["title"] == "ลูกคิดประเมินฟ้า ซีซั่น 2 EP.01 → จุดเริ่มต้น พากย์ไทย"
    assert meta["snippet"]["tags"] == ["Jade Tally", "ลูกคิดประเมินฟ้า", "3D"]
    # YouTube Data API requires defaultLanguage ('th') to also appear inside localizations!
    assert set(meta["localizations"].keys()) == {"th", "en", "vi", "zh-TW", "zh-CN", "es"}
    assert meta["localizations"]["en"]["title"] == "Jade Tally S2 EP01 → Awakening 4K"


def test_hard_channel_lock_refuses_wrong_youtube_channel():
    client = yt.YouTubeClient(
        expected_channel_id=yt.JADETALLY_CHANNEL_ID,
        env={
            "YOUTUBE_JADETALLY_CLIENT_ID_RW": "cid-123",
            "YOUTUBE_JADETALLY_CLIENT_SECRET_RW": "csec-secret-value-xyz",
            "YOUTUBE_JADETALLY_REFRESH_TOKEN_RW": "1//refresh-secret-token",
        },
    )
    client._cached_access_token = "ya29.fake_access_token_12345"
    client._token_expires_mono = 1e18

    def fake_wrong_channel(*args, **kwargs):
        return {
            "items": [
                {
                    "id": "UCLW-tkP08KytzXZrOlb8DyA",
                    "snippet": {"title": "myPasakon", "customUrl": "@mypasakon"},
                }
            ]
        }

    client.request_json = fake_wrong_channel  # type: ignore[method-assign]
    with pytest.raises(yt.ChannelMismatchError, match="HARD CHANNEL LOCK REFUSED"):
        client.verify_channel_lock()


def test_resumable_upload_handles_308_chunk_continuation_and_outputs_translations_url(tmp_path: Path, monkeypatch):
    mp4 = tmp_path / "ep03.mp4"
    mp4.write_bytes(b"0123456789ABCDEF" * 1024)  # 16 KB
    cover = tmp_path / "cover.png"
    cover.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)

    spec_file = tmp_path / "spec.json"
    spec_file.write_text(
        json.dumps(
            {
                "title": "ลูกคิดประเมินฟ้า S2 EP.03 -> ทะลวงด่าน",
                "description": "ตอนใหม่ -> ดูเลย",
                "playlist_id": "PLJadeTallySeason2",
                "localizations": {
                    "en": {"title": "Jade Tally S2 EP03 -> Breakthrough", "description": "New episode"}
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    calls: list[tuple[str, str]] = []

    class FakeHeaders(dict):
        pass

    class FakeHTTPResp:
        def __init__(self, body_obj: dict, headers: dict | None = None):
            self._raw = json.dumps(body_obj).encode("utf-8")
            self.headers = FakeHeaders(headers or {})

        def read(self) -> bytes:
            return self._raw

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    put_count = {"n": 0}

    def fake_urlopen(req, timeout=60):
        url = req.full_url
        method = req.get_method()
        calls.append((method, url))
        if "oauth2.googleapis.com/token" in url:
            return FakeHTTPResp({"access_token": "ya29.test_tok", "expires_in": 3600})
        if "/youtube/v3/channels" in url:
            return FakeHTTPResp(
                {
                    "items": [
                        {
                            "id": yt.JADETALLY_CHANNEL_ID,
                            "snippet": {"title": "Jade Tally", "customUrl": "@JadeTally"},
                            "statistics": {"subscriberCount": "12500"},
                        }
                    ]
                }
            )
        if "uploadType=resumable" in url and method == "POST":
            return FakeHTTPResp({}, headers={"Location": "https://upload.example/session-1"})
        if url == "https://upload.example/session-1" and method == "PUT":
            put_count["n"] += 1
            if put_count["n"] == 1:
                hdrs = FakeHeaders({"Range": "bytes=0-8191"})
                raise urllib.error.HTTPError(url, 308, "Resume Incomplete", hdrs, io.BytesIO(b""))
            return FakeHTTPResp({"id": "vid_S2EP03"})
        if "thumbnails/set" in url:
            return FakeHTTPResp({"items": [{"default": {"url": "https://i.ytimg.com/vi/vid_S2EP03/default.jpg"}}]})
        if "/youtube/v3/playlistItems" in url:
            return FakeHTTPResp({"id": "PLI_01"})
        raise AssertionError(f"Unexpected HTTP call: {method} {url}")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setenv("YOUTUBE_JADETALLY_CLIENT_ID_RW", "cid")
    monkeypatch.setenv("YOUTUBE_JADETALLY_CLIENT_SECRET_RW", "csec")
    monkeypatch.setenv("YOUTUBE_JADETALLY_REFRESH_TOKEN_RW", "1//rt")
    monkeypatch.setattr(yt, "UPLOAD_CHUNK_BYTES", 8192)

    buf = io.StringIO()
    monkeypatch.setattr("sys.stdout", buf)
    rc = yt.main([
        "upload",
        "--video", str(mp4),
        "--spec-json", str(spec_file),
        "--thumbnail", str(cover),
    ])
    assert rc == 0
    out = json.loads(buf.getvalue())
    assert out["video_id"] == "vid_S2EP03"
    assert out["studio_translations_url"] == "https://studio.youtube.com/video/vid_S2EP03/translations"
    assert out["contains_synthetic_media"] is True
    assert out["languages_set"] == ["en", "th"]
    assert out["thumbnail_set"] is True
    assert out["playlist_added"] == "PLJadeTallySeason2"
    assert put_count["n"] == 2  # verified 308 chunk continuation!


def test_unanswered_comments_filter_and_secret_redaction():
    leaked = yt.redact_secrets(
        'error: access_token="ya29.super_secret_999" refresh_token=1//my_refresh_abc',
        ("extra_secret_val",),
    )
    assert "ya29.super_secret_999" not in leaked
    assert "1//my_refresh_abc" not in leaked

    client = yt.YouTubeClient(
        expected_channel_id=yt.JADETALLY_CHANNEL_ID,
        env={
            "YOUTUBE_JADETALLY_CLIENT_ID_RW": "cid",
            "YOUTUBE_JADETALLY_CLIENT_SECRET_RW": "csec",
            "YOUTUBE_JADETALLY_REFRESH_TOKEN_RW": "1//rt",
        },
    )
    client._verified_channel = {"id": yt.JADETALLY_CHANNEL_ID, "title": "Jade Tally"}

    def fake_threads(*args, **kwargs):
        return {
            "items": [
                {
                    "snippet": {
                        "totalReplyCount": 1,
                        "topLevelComment": {
                            "id": "c_answered",
                            "snippet": {
                                "authorDisplayName": "Viewer1",
                                "authorChannelId": {"value": "UC_viewer1"},
                                "textDisplay": "สนุกมากครับ",
                            },
                        },
                    },
                    "replies": {
                        "comments": [
                            {"snippet": {"authorChannelId": {"value": yt.JADETALLY_CHANNEL_ID}, "textDisplay": "ขอบคุณครับ"}}
                        ]
                    },
                },
                {
                    "snippet": {
                        "totalReplyCount": 0,
                        "topLevelComment": {
                            "id": "c_unanswered",
                            "snippet": {
                                "authorDisplayName": "Viewer2",
                                "authorChannelId": {"value": "UC_viewer2"},
                                "textDisplay": "EP3 มาวันไหนครับ",
                            },
                        },
                    },
                },
            ]
        }

    client.request_json = fake_threads  # type: ignore[method-assign]
    unanswered = client.list_comments("vid_S2EP02", unanswered_only=True)
    assert len(unanswered) == 1
    assert unanswered[0]["comment_id"] == "c_unanswered"


def test_upload_returns_0_with_warning_when_thumbnail_or_playlist_fails_after_video_insert(
    tmp_path: Path, monkeypatch
):
    mp4 = tmp_path / "ep77.mp4"
    mp4.write_bytes(b"0123456789ABCDEF" * 64)
    cover = tmp_path / "ep77_cover.png"
    cover.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
    desc_file = tmp_path / "ep77_desc.txt"
    desc_file.write_text(
        "เบื้องหลังตลาดการเงินและความจริงเรื่องสเปรด\nภาพและเสียงสร้างด้วย AI\n#BLACKLIQUIDITY #เทรดทอง",
        encoding="utf-8",
    )

    monkeypatch.setenv("YOUTUBE_JADETALLY_CLIENT_ID_RW", "cid")
    monkeypatch.setenv("YOUTUBE_JADETALLY_CLIENT_SECRET_RW", "csec")
    monkeypatch.setenv("YOUTUBE_BLACKLIQUIDITY_REFRESH_TOKEN_RW", "1//bl_rt")

    monkeypatch.setattr(
        yt.YouTubeClient,
        "resumable_upload_video",
        lambda self, video_path, metadata, parts="snippet,status": {"id": "UYvrR6xi1Gg"},
    )

    def fail_set_thumbnail(self, video_id: str, image_path: Path):
        raise yt.YouTubeCLIError(
            "YouTube API POST thumbnails/set failed (HTTP 403): "
            "The authenticated user doesn't have permissions to upload and set custom video thumbnails"
        )

    def fail_add_playlist(self, video_id: str, playlist_id: str):
        raise yt.YouTubeCLIError("YouTube API POST playlistItems failed (HTTP 404): playlistNotFound")

    monkeypatch.setattr(yt.YouTubeClient, "set_thumbnail", fail_set_thumbnail)
    monkeypatch.setattr(yt.YouTubeClient, "add_to_playlist", fail_add_playlist)

    out_buf = io.StringIO()
    err_buf = io.StringIO()
    monkeypatch.setattr("sys.stdout", out_buf)
    monkeypatch.setattr("sys.stderr", err_buf)

    rc = yt.main(
        [
            "--channel",
            "blackliquidity",
            "upload",
            "--video",
            str(mp4),
            "--title",
            "แฉกลไกสเปรด EP.77 ทำไมไม้สั้นเสียเปรียบ",
            "--description-file",
            str(desc_file),
            "--privacy",
            "public",
            "--thumbnail",
            str(cover),
            "--playlist-id",
            "PLMissing123",
        ]
    )
    assert rc == 0
    payload = json.loads(out_buf.getvalue())
    assert payload["ok"] is True
    assert payload["video_id"] == "UYvrR6xi1Gg"
    assert payload["shorts_url"] == "https://www.youtube.com/shorts/UYvrR6xi1Gg"
    assert payload["thumbnail_set"] is False
    assert "custom video thumbnails" in payload["thumbnail_warning"]
    assert payload["playlist_added"] is None
    assert "playlistNotFound" in payload["playlist_warning"]
    err_text = err_buf.getvalue()
    assert "WARNING: custom thumbnail skipped for uploaded video UYvrR6xi1Gg" in err_text


def test_standalone_thumbnail_verb_still_fails_nonzero_on_403(tmp_path: Path, monkeypatch):
    cover = tmp_path / "cover.png"
    cover.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)

    monkeypatch.setenv("YOUTUBE_JADETALLY_CLIENT_ID_RW", "cid")
    monkeypatch.setenv("YOUTUBE_JADETALLY_CLIENT_SECRET_RW", "csec")
    monkeypatch.setenv("YOUTUBE_BLACKLIQUIDITY_REFRESH_TOKEN_RW", "1//bl_rt")

    def fail_set_thumbnail(self, video_id: str, image_path: Path):
        raise yt.YouTubeCLIError(
            "YouTube API POST thumbnails/set failed (HTTP 403): "
            "The authenticated user doesn't have permissions to upload and set custom video thumbnails"
        )

    monkeypatch.setattr(yt.YouTubeClient, "set_thumbnail", fail_set_thumbnail)
    err_buf = io.StringIO()
    monkeypatch.setattr("sys.stderr", err_buf)

    rc = yt.main(
        [
            "--channel",
            "blackliquidity",
            "thumbnail",
            "--video-id",
            "UYvrR6xi1Gg",
            "--image",
            str(cover),
        ]
    )
    assert rc == 2
    assert "ERROR:" in err_buf.getvalue()


def test_bl_multi_drip_records_published_without_retry_when_thumbnail_skipped(tmp_path: Path):
    import subprocess
    from tools import bl_multi_drip as drip

    manifest_file = tmp_path / "manifest.json"
    manifest_file.write_text(
        json.dumps(
            {
                "episodes": [
                    {
                        "episode_id": "BL_EP77",
                        "video_path": "/tmp/ep77.mp4",
                        "title": "แฉกลไกสเปรด EP.77 ทำไมไม้สั้นเสียเปรียบ",
                        "description": "ความจริงเรื่องสเปรด ภาพและเสียงสร้างด้วย AI",
                        "tags": ["#BLACKLIQUIDITY", "#เทรดทอง"],
                        "thumbnail_path": "/tmp/ep77_cover.png",
                        "platforms": ["youtube"],
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    state_dir = tmp_path / "state"
    calls = {"n": 0}

    def fake_yt_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
        calls["n"] += 1
        return subprocess.CompletedProcess(
            cmd,
            0,
            stdout=json.dumps(
                {
                    "ok": True,
                    "video_id": "UYvrR6xi1Gg",
                    "shorts_url": "https://www.youtube.com/shorts/UYvrR6xi1Gg",
                    "thumbnail_set": False,
                    "thumbnail_warning": "HTTP 403 custom video thumbnails",
                }
            ),
            stderr="yt_jadetally: WARNING: custom thumbnail skipped for uploaded video UYvrR6xi1Gg\n",
        )

    r1 = drip.plan_and_run_drip(
        manifest_path=manifest_file,
        state_dir=state_dir,
        slots_csv="09:30,14:30,19:30",
        live=True,
        use_infisical=False,
        now_dt=drip.parse_now("2026-12-18T15:02:00+07:00"),
        runner=fake_yt_runner,
    )
    assert r1["ok"] is True
    assert calls["n"] == 1
    assert r1["dispatches"][0]["event"] == "published_youtube"
    assert r1["dispatches"][0]["video_id"] == "UYvrR6xi1Gg"
    assert r1["dispatches"][0]["thumbnail_warning"] == "HTTP 403 custom video thumbnails"

    # Second tick must skip as already published (zero duplicate uploads!)
    r2 = drip.plan_and_run_drip(
        manifest_path=manifest_file,
        state_dir=state_dir,
        slots_csv="09:30,14:30,19:30",
        live=True,
        use_infisical=False,
        now_dt=drip.parse_now("2026-12-18T15:10:00+07:00"),
        runner=fake_yt_runner,
    )
    assert r2["ok"] is True
    assert calls["n"] == 1
    assert r2["dispatches"][0]["event"] == "skipped_already_published"

