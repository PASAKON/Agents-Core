"""Offline unit tests for `--channel blackliquidity` in `tools/yt_jadetally.py` and `scripts/youtube-jadetally-auth.py`."""
from __future__ import annotations

import importlib.util
import io
import json
from pathlib import Path
import struct
import subprocess
import urllib.error
import urllib.request
import zlib

import pytest

from tools import yt_jadetally as yt

ROOT = Path(__file__).resolve().parent.parent
CHECK_POST_TEXT_SH = ROOT / "scripts" / "check-post-text.sh"
AUTH_SCRIPT_PATH = ROOT / "scripts" / "youtube-jadetally-auth.py"


def _load_auth_module():
    spec = importlib.util.spec_from_file_location("youtube_jadetally_auth", AUTH_SCRIPT_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_real_png(width: int, height: int) -> bytes:
    """Construct a valid minimal PNG with real IHDR dimensions using stdlib `struct` + `zlib`."""
    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw_scanlines = b"".join(b"\x00" + (b"\x00\x00\x00" * width) for _ in range(height))
    idat = zlib.compress(raw_scanlines)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


def test_channel_profiles_default_jadetally_and_blackliquidity_hard_lock():
    # Default remains jadetally
    c_default = yt.YouTubeClient(
        env={
            "YOUTUBE_JADETALLY_CLIENT_ID_RW": "cid",
            "YOUTUBE_JADETALLY_CLIENT_SECRET_RW": "csec",
            "YOUTUBE_JADETALLY_REFRESH_TOKEN_RW": "1//jt",
        }
    )
    assert c_default.channel == "jadetally"
    assert c_default.expected_channel_id == "UCR_-P9I4Cyp5iDCltw7fk5w"
    assert c_default.refresh_token_env == "YOUTUBE_JADETALLY_REFRESH_TOKEN_RW"

    # blackliquidity locks strictly to UCOAepnUB9kmEj75ofIrbgjg and YOUTUBE_BLACKLIQUIDITY_REFRESH_TOKEN_RW
    c_bl = yt.YouTubeClient(
        channel="blackliquidity",
        env={
            "YOUTUBE_JADETALLY_CLIENT_ID_RW": "cid",
            "YOUTUBE_JADETALLY_CLIENT_SECRET_RW": "csec",
            "YOUTUBE_BLACKLIQUIDITY_REFRESH_TOKEN_RW": "1//bl",
        },
    )
    assert c_bl.expected_channel_id == "UCOAepnUB9kmEj75ofIrbgjg"
    assert c_bl.refresh_token_env == "YOUTUBE_BLACKLIQUIDITY_REFRESH_TOKEN_RW"

    # Attempting to weaken the channel ID lock for blackliquidity fails immediately
    with pytest.raises(yt.ChannelMismatchError, match="HARD CHANNEL LOCK REFUSED"):
        yt.YouTubeClient(channel="blackliquidity", expected_channel_id="UCR_-P9I4Cyp5iDCltw7fk5w")

    # If mine=true returns Jade Tally instead of BLACK LIQUIDITY, verify_channel_lock refuses
    c_bl._cached_access_token = "ya29.fake_bl_tok"
    c_bl._token_expires_mono = 1e18
    c_bl.request_json = lambda *a, **kw: {  # type: ignore[method-assign]
        "items": [{"id": "UCR_-P9I4Cyp5iDCltw7fk5w", "snippet": {"title": "Jade Tally", "customUrl": "@JadeTally"}}]
    }
    with pytest.raises(yt.ChannelMismatchError, match="UCOAepnUB9kmEj75ofIrbgjg"):
        c_bl.verify_channel_lock()


def test_blackliquidity_never_emits_unicode_arrow_and_passes_check_post_text_social(tmp_path: Path):
    dirty_title = 'แฉกลโกงโบรกเถื่อน -> ถอนเงินไม่ได้ — «ระวัง» “ผู้เสียหาย” 3×10…'
    dirty_desc = (
        "ทำไมพอร์ตถึงถูกล็อก -> จุดสังเกตก่อนโอนเงิน\n"
        "1· สเปรดถ่างผิดปกติ — กราฟค้าง\n"
        "2– อ้างโบนัสก้อนโต… แล้วบังคับเติมเงิน «ห้ามโอนเพิ่ม» ← จำไว้\n"
        "ภาพและเสียงสร้างด้วย AI\n"
        "#BLACKLIQUIDITY #เตือนภัยลงทุน #เทรดทอง #XAUUSD"
    )
    clean_title = yt.sanitize_youtube_title(dirty_title, lang="th", channel="blackliquidity")
    clean_desc = yt.sanitize_youtube_description(dirty_desc, lang="th", channel="blackliquidity")

    assert "→" not in clean_title and "←" not in clean_title
    assert "→" not in clean_desc and "←" not in clean_desc
    for banned in yt.BANNED_SOCIAL_CHARS:
        assert banned not in clean_title
        assert banned not in clean_desc

    # Truncation for blackliquidity uses '...' (ASCII), never '…' (U+2026)
    long_bl_title = "แฉโบรกเถื่อน " + ("ก" * 95)
    truncated = yt.sanitize_youtube_title(long_bl_title, lang="th", truncate=True, channel="blackliquidity")
    assert len(truncated) <= 100
    assert truncated.endswith("...")
    assert "…" not in truncated

    # Verify against real scripts/check-post-text.sh --mode social
    out_file = tmp_path / "sanitized_bl.txt"
    out_file.write_text(f"{clean_title}\n\n{clean_desc}\n{truncated}\n", encoding="utf-8")
    cp = subprocess.run(
        ["bash", str(CHECK_POST_TEXT_SH), "--mode", "social", "--no-warn", str(out_file)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert cp.returncode == 0, cp.stdout + cp.stderr


@pytest.mark.parametrize(
    "bad_text",
    [
        "สมัครที่นี่ https://mooniex.com/c/@blackliquidity",
        "ดูรายละเอียด http://example.com/rebate",
        "คลิกลิงก์ mooniex.com ได้เลย",
        "สมัครผ่าน clicks.pipaffiliates.com/c?c=1371560",
        "ย้ายพาร์ทเนอร์ one.exnessonelink.com/a/111155019",
        "รวมลิงก์ linktr.ee/blackliquidity",
        "กรอกรหัสพันธมิตร 898DY ตอนเปิดพอร์ต",
        "ใส่โค้ด898DYรับรีเบตทันที",
        "ใช้โค้ด QPHQ7 หรือ MNVIP30",
    ],
)
def test_blackliquidity_rule7_rejects_urls_and_partner_codes(bad_text: str):
    with pytest.raises(yt.MetadataValidationError, match="Rule 7"):
        yt.build_video_insert_metadata(
            title="แฉโบรกเถื่อน EP.01",
            description=bad_text,
            channel="blackliquidity",
        )
    with pytest.raises(yt.MetadataValidationError, match="Rule 7"):
        yt.build_video_insert_metadata(
            title=bad_text[:90],
            description="เนื้อหาสะอาด ไม่มีลิงก์ ภาพและเสียงสร้างด้วย AI",
            channel="blackliquidity",
        )


def test_blackliquidity_enforces_contains_synthetic_media_true():
    with pytest.raises(yt.MetadataValidationError, match="containsSyntheticMedia=True"):
        yt.build_video_insert_metadata(
            title="แฉกลโกงโบรกเถื่อน EP.02",
            description="ส่วนลิงก์ เดี๋ยวแอดมินส่งให้ ภาพและเสียงสร้างด้วย AI",
            contains_synthetic_media=False,
            channel="blackliquidity",
        )

    meta = yt.build_video_insert_metadata(
        title="แฉกลโกงโบรกเถื่อน EP.02 ($15/lot)",
        description="ส่วนลิงก์ เดี๋ยวแอดมินส่งให้ ภาพและเสียงสร้างด้วย AI",
        tags=["BLACKLIQUIDITY", "เตือนภัยลงทุน", "XAUUSD"],
        privacy="public",
        channel="blackliquidity",
    )
    assert meta["status"]["containsSyntheticMedia"] is True


def test_branding_subcommands_set_banner_update_channel_and_set_watermark(tmp_path: Path, monkeypatch):
    banner_png = tmp_path / "banner.png"
    banner_png.write_bytes(_make_real_png(32, 18))

    wm_good = tmp_path / "wm_150x150.png"
    wm_good.write_bytes(_make_real_png(150, 150))

    wm_bad = tmp_path / "wm_200x200.png"
    wm_bad.write_bytes(_make_real_png(200, 200))

    calls: list[tuple[str, str, bytes | None]] = []

    class FakeResp:
        def __init__(self, payload: dict | None):
            self._raw = json.dumps(payload).encode("utf-8") if payload is not None else b""
            self.headers = {}

        def read(self) -> bytes:
            return self._raw

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_urlopen(req: urllib.request.Request, timeout: float = 60.0):
        url = req.full_url
        method = req.get_method()
        calls.append((method, url, req.data))
        if "oauth2.googleapis.com/token" in url:
            return FakeResp({"access_token": "ya29.bl_tok", "expires_in": 3600})
        if "/youtube/v3/channels" in url and method == "GET":
            if "brandingSettings" in url:
                return FakeResp(
                    {
                        "items": [
                            {
                                "id": yt.BLACKLIQUIDITY_CHANNEL_ID,
                                "brandingSettings": {
                                    "channel": {
                                        "title": "BLACK LIQUIDITY",
                                        "country": "TH",
                                        "defaultLanguage": "th",
                                        "keywords": "old_kw",
                                    }
                                },
                            }
                        ]
                    }
                )
            return FakeResp(
                {
                    "items": [
                        {
                            "id": yt.BLACKLIQUIDITY_CHANNEL_ID,
                            "snippet": {"title": "BLACK LIQUIDITY", "customUrl": "@black-liquidity"},
                            "statistics": {"subscriberCount": "100"},
                        }
                    ]
                }
            )
        if "upload/youtube/v3/channelBanners/insert" in url and method == "POST":
            return FakeResp({"url": "https://yt3.ggpht.com/banner_ext_123"})
        if "/youtube/v3/channels" in url and method == "PUT":
            body = json.loads((req.data or b"{}").decode("utf-8"))
            return FakeResp(body)
        if "upload/youtube/v3/watermarks/set" in url and method == "POST":
            assert f"channelId={yt.BLACKLIQUIDITY_CHANNEL_ID}" in url
            return FakeResp(None)  # 204 No Content empty body
        raise AssertionError(f"Unexpected HTTP request: {method} {url}")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setenv("YOUTUBE_JADETALLY_CLIENT_ID_RW", "cid")
    monkeypatch.setenv("YOUTUBE_JADETALLY_CLIENT_SECRET_RW", "csec")
    monkeypatch.setenv("YOUTUBE_BLACKLIQUIDITY_REFRESH_TOKEN_RW", "1//bl_rt")

    # 1. set-banner (subcommand --channel position)
    buf = io.StringIO()
    monkeypatch.setattr("sys.stdout", buf)
    rc = yt.main(["set-banner", "--channel", "blackliquidity", "--file", str(banner_png)])
    assert rc == 0
    banner_out = json.loads(buf.getvalue())
    assert banner_out["banner_external_url"] == "https://yt3.ggpht.com/banner_ext_123"
    assert banner_out["preserved_channel_fields"] == ["country", "defaultLanguage", "keywords", "title"]
    put_banner_body = json.loads((calls[-1][2] or b"{}").decode("utf-8"))
    assert put_banner_body["id"] == yt.BLACKLIQUIDITY_CHANNEL_ID
    assert put_banner_body["brandingSettings"]["image"]["bannerExternalUrl"] == "https://yt3.ggpht.com/banner_ext_123"
    assert put_banner_body["brandingSettings"]["channel"]["country"] == "TH"

    # 2. update-channel rejects banned social glyph & Rule 7 URL, then succeeds on clean Thai text
    err_buf = io.StringIO()
    monkeypatch.setattr("sys.stderr", err_buf)
    assert yt.main([
        "update-channel",
        "--channel", "blackliquidity",
        "--description", "แฉโบรกเถื่อน — คลิก https://mooniex.com",
    ]) == 2

    buf = io.StringIO()
    monkeypatch.setattr("sys.stdout", buf)
    rc = yt.main([
        "--channel", "blackliquidity",
        "update-channel",
        "--description", "เบื้องหลังตลาดการเงินและความจริงที่รายย่อยต้องรู้ ภาพและเสียงสร้างด้วย AI",
        "--keywords", "BLACKLIQUIDITY เตือนภัยลงทุน XAUUSD",
    ])
    assert rc == 0
    upd_out = json.loads(buf.getvalue())
    assert upd_out["channel_id"] == yt.BLACKLIQUIDITY_CHANNEL_ID
    assert upd_out["keywords"] == "BLACKLIQUIDITY เตือนภัยลงทุน XAUUSD"
    put_ch_body = json.loads((calls[-1][2] or b"{}").decode("utf-8"))
    assert put_ch_body["brandingSettings"]["channel"]["country"] == "TH"
    assert "ภาพและเสียงสร้างด้วย AI" in put_ch_body["brandingSettings"]["channel"]["description"]

    # 3. set-watermark rejects 200x200 PNG, accepts 150x150 PNG
    assert yt.main(["set-watermark", "--channel", "blackliquidity", "--file", str(wm_bad)]) == 2

    buf = io.StringIO()
    monkeypatch.setattr("sys.stdout", buf)
    rc = yt.main([
        "set-watermark",
        "--channel", "blackliquidity",
        "--file", str(wm_good),
        "--timing-type", "fromStart",
        "--offset-ms", "0",
    ])
    assert rc == 0
    wm_out = json.loads(buf.getvalue())
    assert wm_out["dimensions_px"] == [150, 150]
    assert wm_out["timing_type"] == "offsetFromStart"


def test_oauth_auth_script_supports_blackliquidity_and_jadetally(monkeypatch):
    auth_mod = _load_auth_module()

    # Default remains jadetally
    args_default = auth_mod.build_parser().parse_args([])
    assert args_default.channel == "jadetally"
    assert auth_mod.resolve_expected_channel_id(args_default.channel, args_default.channel_id) == "UCR_-P9I4Cyp5iDCltw7fk5w"

    # blackliquidity locks to UCOAepnUB9kmEj75ofIrbgjg and YOUTUBE_BLACKLIQUIDITY_REFRESH_TOKEN_RW
    args_bl = auth_mod.build_parser().parse_args(["--channel", "blackliquidity"])
    assert args_bl.channel == "blackliquidity"
    locked = auth_mod.resolve_expected_channel_id(args_bl.channel, args_bl.channel_id)
    assert locked == "UCOAepnUB9kmEj75ofIrbgjg"

    put_cmd = auth_mod.build_infisical_put_command(
        channel="blackliquidity",
        expected_channel_id=locked,
        expires="on-revoke",
        today="2026-12-18",
    )
    assert "YOUTUBE_BLACKLIQUIDITY_REFRESH_TOKEN_RW" in put_cmd
    assert "--stdin" in put_cmd

    # Wrong channel returned by Google OAuth exits before writing to Infisical
    monkeypatch.setattr(
        auth_mod,
        "http_json",
        lambda *a, **kw: {
            "items": [
                {
                    "id": "UCR_-P9I4Cyp5iDCltw7fk5w",
                    "snippet": {"title": "Jade Tally", "customUrl": "@JadeTally"},
                    "statistics": {},
                }
            ]
        },
    )
    with pytest.raises(SystemExit):
        auth_mod.verify_youtube_channel("ya29.fake", locked, channel="blackliquidity")

    # Exact UCOAepnUB9kmEj75ofIrbgjg passes
    monkeypatch.setattr(
        auth_mod,
        "http_json",
        lambda *a, **kw: {
            "items": [
                {
                    "id": "UCOAepnUB9kmEj75ofIrbgjg",
                    "snippet": {"title": "TRADER UNCUT", "customUrl": "@traderuncut"},
                    "statistics": {"subscriberCount": "42", "videoCount": "3", "viewCount": "900"},
                }
            ]
        },
    )
    info = auth_mod.verify_youtube_channel("ya29.fake", locked, channel="blackliquidity")
    assert info["id"] == "UCOAepnUB9kmEj75ofIrbgjg"


def test_update_channel_allows_canonical_bio_link_but_rejects_other_links(monkeypatch):
    monkeypatch.setenv("YOUTUBE_JADETALLY_CLIENT_ID_RW", "cid")
    monkeypatch.setenv("YOUTUBE_JADETALLY_CLIENT_SECRET_RW", "csec")
    monkeypatch.setenv("YOUTUBE_BLACKLIQUIDITY_REFRESH_TOKEN_RW", "1//bl_rt")

    buf = io.StringIO()
    monkeypatch.setattr("sys.stdout", buf)
    rc_ok = yt.main([
        "update-channel",
        "--channel", "blackliquidity",
        "--description", "ผ่าความจริงตลาดการเงิน\nช่องทางติดต่อทางการ mooniex.com/c/@blackliquidity\nภาพและเสียงผู้ดำเนินรายการในคลิปสร้างด้วย AI",
        "--dry-run",
    ])
    assert rc_ok == 0

    err = io.StringIO()
    monkeypatch.setattr("sys.stderr", err)
    rc_bad = yt.main([
        "update-channel",
        "--channel", "blackliquidity",
        "--description", "ผ่าความจริงตลาดการเงิน clicks.pipaffiliates.com/c?c=1371560",
        "--dry-run",
    ])
    assert rc_bad == 2
