"""Unit tests for the Single-Door TikTok `--draft` `copy_post` Code Gate (CEO 23:46 TH, 2026-12-29)."""
from __future__ import annotations

import json
import subprocess
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from tools import bl_flow_manager as bfm
from tools import tiktok_post as tp

FAKE_KEY = "test-client-key"
FAKE_SECRET = "test-client-val"
OLD_ACCESS = "test-access-old"
NEW_ACCESS = "test-access-new"
OLD_REFRESH = "test-refresh-old"
NEW_REFRESH = "test-refresh-new"
FAKE_CARD_ID = "Q-20261229-2350-ab12"


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    state_dir = tmp_path / "tiktok"
    media_dir = tmp_path / "tiktok-media"
    state_dir.mkdir(parents=True, exist_ok=True)
    media_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("TIKTOK_CLIENT_KEY", FAKE_KEY)
    monkeypatch.setenv("TIKTOK_CLIENT_SECRET", FAKE_SECRET)
    monkeypatch.setenv("TIKTOK_STATE_DIR", str(state_dir))
    monkeypatch.setenv("TIKTOK_MEDIA_DIR", str(media_dir))
    monkeypatch.setattr(tp, "STATE_DIR", state_dir)
    monkeypatch.setattr(tp, "MEDIA_STAGE_DIR", media_dir)

    def _no_net(*_a, **_kw):
        raise AssertionError("real network call attempted")

    monkeypatch.setattr(urllib.request, "urlopen", _no_net)


def _write_tok(tmp_path: Path, account: str = "black_liquidity") -> Path:
    return tp.write_json_0600(
        tmp_path / "tiktok" / f"tokens-{account}.json",
        {
            "account": account,
            "open_id": f"open_{account}",
            "access_token": OLD_ACCESS,
            "refresh_token": OLD_REFRESH,
        },
    )


def _make_cover(tmp_path: Path, name: str = "cover.jpg") -> Path:
    p = tmp_path / name
    p.write_bytes(b"\xff\xd8\xff\xe0COVER_BYTES")
    return p


def _make_mp4(tmp_path: Path, name: str = "clip.mp4") -> Path:
    p = tmp_path / name
    p.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"0" * 64)
    return p


def _refresh_resp() -> tuple[int, dict[str, str], bytes]:
    return 200, {}, json.dumps({
        "open_id": "open_black_liquidity",
        "scope": tp.DEFAULT_SCOPES,
        "access_token": NEW_ACCESS,
        "expires_in": 86400,
        "refresh_token": NEW_REFRESH,
        "refresh_expires_in": 86400 * 30,
        "token_type": "Bearer",
    }).encode("utf-8")


def _auth_fail(code: str = "access_token_invalid", status: int = 401) -> tuple[int, dict[str, str], bytes]:
    return status, {}, json.dumps({
        "error": {"code": code, "message": "expired", "log_id": "log_exp"},
    }).encode("utf-8")


def test_post_draft_refuses_missing_cover_or_desc_before_http(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    _write_tok(tmp_path)
    mp4 = _make_mp4(tmp_path)
    cover = _make_cover(tmp_path)
    calls: list[str] = []
    monkeypatch.setattr(tp, "_http_request", lambda m, u, h, b=None: calls.append(u))

    # Missing cover
    rc1 = tp.main([
        "post", "--account", "black_liquidity", "--file", str(mp4), "--draft",
        "--description", "เรื่องจริง #blackliquidity #forex",
    ])
    assert rc1 == 2
    assert calls == []
    assert "--cover" in capsys.readouterr().err

    # Missing description
    rc2 = tp.main([
        "post", "--account", "black_liquidity", "--file", str(mp4), "--draft",
        "--cover", str(cover),
    ])
    assert rc2 == 2
    assert calls == []
    assert "description" in capsys.readouterr().err.lower()

    # Non-image cover
    bad_cover = tmp_path / "cover.txt"
    bad_cover.write_text("not image", encoding="utf-8")
    rc3 = tp.main([
        "post", "--account", "black_liquidity", "--file", str(mp4), "--draft",
        "--cover", str(bad_cover),
        "--description", "เรื่องจริง #blackliquidity #forex",
    ])
    assert rc3 == 2
    assert calls == []


@pytest.mark.parametrize(
    "account,bad_desc",
    [
        ("black_liquidity", "ไม่มีแท็กเลยครับ"),
        ("black_liquidity", "ครบเกินห้าแท็ก #blackliquidity #a #b #c #d"),
        ("black_liquidity", "ผิดแบรนด์ #forex #blackliquidity"),
        ("mypasakon", "ผิดแบรนด์ #blackliquidity #gold"),
        ("black_liquidity", "ติดกัน #blackliquidity#forex"),
        ("black_liquidity", "หลุด EXP-20261229-01 #blackliquidity #forex"),
        ("black_liquidity", "หลุด K-20261229-004 #blackliquidity #forex"),
        ("black_liquidity", "มีขีดยาว — ห้ามใช้ #blackliquidity #forex"),
    ],
)
def test_validate_draft_description_blocks_bad_tags_and_humanvoice(account: str, bad_desc: str):
    with pytest.raises(tp.TikTokDraftGateError):
        tp.validate_draft_description(account, bad_desc)


def test_post_draft_valid_emits_copy_post_card_and_prints_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    _write_tok(tmp_path)
    mp4 = _make_mp4(tmp_path)
    cover = _make_cover(tmp_path)
    desc_file = tmp_path / "desc.txt"
    desc_file.write_text("สรุปข่าวทองวันนี้ #blackliquidity #ทองคำ #xauusd #เทรดทอง", encoding="utf-8")

    monkeypatch.setattr(tp, "verify_creator_account_match", lambda a, **_kw: {"creator_username": a})

    def fake_http(method: str, url: str, headers: dict[str, str], body: bytes | None = None):
        if url == tp.INBOX_VIDEO_INIT_URL:
            return 200, {}, json.dumps({
                "data": {"publish_id": "v_inbox~v2.111", "upload_url": "https://open-upload.tiktokapis.com/up"},
                "error": {"code": "ok", "message": ""},
            }).encode("utf-8")
        if url.startswith("https://open-upload.tiktokapis.com/"):
            return 201, {}, b""
        if url == tp.STATUS_FETCH_URL:
            return 200, {}, json.dumps({
                "data": {"status": "SEND_TO_USER_INBOX"},
                "error": {"code": "ok", "message": ""},
            }).encode("utf-8")
        raise AssertionError(f"unexpected {url}")

    captured_cmd: dict[str, Any] = {}

    def fake_ask_run(cmd, cwd=None, env=None, text=True, capture_output=True):
        captured_cmd["cmd"] = cmd
        captured_cmd["env"] = env
        return subprocess.CompletedProcess(cmd, 0, stdout=f"card_id: {FAKE_CARD_ID}\n", stderr="")

    monkeypatch.setattr(tp, "_http_request", fake_http)
    monkeypatch.setattr(tp.subprocess, "run", _wrap_only_ask_run(fake_ask_run))

    rc = tp.main([
        "post",
        "--account", "black_liquidity",
        "--file", str(mp4),
        "--draft",
        "--cover", str(cover),
        "--description-file", str(desc_file),
        "--title", "ทองพุ่งแรง",
        "--ep", "EP.88",
        "--timing-post", "ลง 19:00 น.",
    ])
    assert rc == 0
    out = capsys.readouterr().out
    assert "publish_id: v_inbox~v2.111" in out
    assert f"copy_post_card_id: {FAKE_CARD_ID}" in out

    cmd = captured_cmd["cmd"]
    assert captured_cmd["env"]["AGY_NO_WATCH"] == "1"
    assert "--template" in cmd and cmd[cmd.index("--template") + 1] == "copy_post"
    assert "--quiet" in cmd
    assert cmd[cmd.index("--media") + 1] == str(cover)
    fields = json.loads(cmd[cmd.index("--fields") + 1])
    assert fields["title"] == "ทองพุ่งแรง"
    assert fields["channel"] == "Black Liquidity"
    assert fields["episode"] == "EP.88"
    assert fields["timing_post"] == "ลง 19:00 น."
    assert fields["publish_id"] == "v_inbox~v2.111"
    assert "#blackliquidity" in fields["caption_text"]


def _wrap_only_ask_run(fake_ask_run):
    real_run = subprocess.run

    def _dispatch(cmd, *args, **kwargs):
        if isinstance(cmd, list) and any("ask_run.py" in str(x) for x in cmd):
            return fake_ask_run(cmd, *args, **kwargs)
        return real_run(cmd, *args, **kwargs)

    return _dispatch


def test_post_draft_fails_closed_if_copy_post_card_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    _write_tok(tmp_path)
    mp4 = _make_mp4(tmp_path)
    cover = _make_cover(tmp_path)
    monkeypatch.setattr(tp, "verify_creator_account_match", lambda a, **_kw: {"creator_username": a})
    monkeypatch.setattr(tp, "_http_request", lambda m, u, h, b=None: (
        (200, {}, json.dumps({"data": {"publish_id": "v_inbox~v2.222", "upload_url": "https://open-upload.tiktokapis.com/up"}, "error": {"code": "ok"}}).encode())
        if u == tp.INBOX_VIDEO_INIT_URL
        else (201, {}, b"") if u.startswith("https://open-upload.tiktokapis.com/")
        else (200, {}, json.dumps({"data": {"status": "SEND_TO_USER_INBOX"}, "error": {"code": "ok"}}).encode())
    ))
    monkeypatch.setattr(tp, "emit_copy_post_card", lambda **_kw: (_ for _ in ()).throw(tp.TikTokError("no Q-id")))

    rc = tp.main([
        "post", "--account", "black_liquidity", "--file", str(mp4), "--draft",
        "--cover", str(cover), "--description", "ข้อความผ่าน #blackliquidity #เทรดทอง",
    ])
    assert rc == 1
    assert "no Q-id" in capsys.readouterr().err


def test_post_draft_called_by_flow_manager_skips_gate_and_copy_post(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    _write_tok(tmp_path)
    mp4 = _make_mp4(tmp_path)
    card_calls: list[dict] = []
    monkeypatch.setattr(tp, "verify_creator_account_match", lambda a, **_kw: {"creator_username": a})
    monkeypatch.setattr(tp, "emit_copy_post_card", lambda **kw: card_calls.append(kw) or FAKE_CARD_ID)
    monkeypatch.setattr(tp, "_http_request", lambda m, u, h, b=None: (
        (200, {}, json.dumps({"data": {"publish_id": "v_inbox~v2.333", "upload_url": "https://open-upload.tiktokapis.com/up"}, "error": {"code": "ok"}}).encode())
        if u == tp.INBOX_VIDEO_INIT_URL
        else (201, {}, b"") if u.startswith("https://open-upload.tiktokapis.com/")
        else (200, {}, json.dumps({"data": {"status": "SEND_TO_USER_INBOX"}, "error": {"code": "ok"}}).encode())
    ))

    rc = tp.main([
        "post", "--account", "black_liquidity", "--file", str(mp4), "--draft",
        "--called-by-flow-manager",
    ])
    assert rc == 0
    assert card_calls == []
    assert "copy_post_card_id" not in capsys.readouterr().out


def test_post_photo_draft_gate_and_copy_post_media_uses_cover_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    _write_tok(tmp_path, "mypasakon")
    img0 = _make_cover(tmp_path, "s0.png")
    img1 = _make_cover(tmp_path, "s1.png")
    calls: list[str] = []
    monkeypatch.setattr(tp, "_http_request", lambda m, u, h, b=None: calls.append(u))

    # Missing description refused exit 2 before staging/HTTP
    rc_bad = tp.main([
        "post-photo", "--account", "mypasakon", "--draft", "--images", str(img0), str(img1),
    ])
    assert rc_bad == 2
    assert calls == []
    assert list((tmp_path / "tiktok-media").iterdir()) == []

    # Happy path emits copy_post with cover = images[1]
    monkeypatch.setattr(tp, "verify_creator_account_match", lambda a, **_kw: {"creator_username": a})
    monkeypatch.setattr(tp, "_http_request", lambda m, u, h, b=None: (
        (200, {}, json.dumps({"data": {"publish_id": "p_inbox~v2.444"}, "error": {"code": "ok"}}).encode())
        if u == tp.CONTENT_INIT_URL
        else (200, {}, json.dumps({"data": {"status": "SEND_TO_USER_INBOX"}, "error": {"code": "ok"}}).encode())
    ))
    seen_card: dict[str, Any] = {}
    monkeypatch.setattr(tp, "emit_copy_post_card", lambda **kw: seen_card.update(kw) or FAKE_CARD_ID)

    rc_ok = tp.main([
        "post-photo", "--account", "mypasakon", "--draft",
        "--images", str(img0), str(img1), "--cover-index", "1",
        "--title", "สรุป 2 ข้อ", "--description", "อ่านจบเข้าใจ #mypasakon #เทรดทอง",
    ])
    assert rc_ok == 0
    assert seen_card["cover_path"] == img1
    payload = json.loads(capsys.readouterr().out.strip())
    assert payload["copy_post_card_id"] == FAKE_CARD_ID


def test_auto_refresh_once_on_401_and_access_token_invalid(tmp_path: Path):
    _write_tok(tmp_path)
    mp4 = _make_mp4(tmp_path)
    img = _make_cover(tmp_path, "slide.png")

    # 1. query_creator_info: 401 -> refresh -> retry ok
    ci_calls: list[str] = []

    def ci_http(method: str, url: str, headers: dict[str, str], body: bytes | None = None):
        ci_calls.append(f"{url}:{headers.get('Authorization', '')}")
        if url == tp.CREATOR_INFO_URL:
            if headers.get("Authorization") == f"Bearer {OLD_ACCESS}":
                return _auth_fail("access_token_invalid", 401)
            return 200, {}, json.dumps({"data": {"creator_username": "black_liquidity"}, "error": {"code": "ok"}}).encode()
        if url == tp.TOKEN_URL:
            return _refresh_resp()
        raise AssertionError(url)

    data = tp.query_creator_info("black_liquidity", state_dir=tmp_path / "tiktok", http_fn=ci_http)
    assert data["creator_username"] == "black_liquidity"
    assert sum(1 for c in ci_calls if c.startswith(tp.TOKEN_URL)) == 1

    # 2. post_video: video/init access_token_invalid (HTTP 200) -> refresh -> retry ok
    _write_tok(tmp_path)
    vid_refresh = 0

    def vid_http(method: str, url: str, headers: dict[str, str], body: bytes | None = None):
        nonlocal vid_refresh
        if url == tp.TOKEN_URL:
            vid_refresh += 1
            return _refresh_resp()
        if url == tp.INBOX_VIDEO_INIT_URL:
            if headers.get("Authorization") == f"Bearer {OLD_ACCESS}":
                return _auth_fail("access_token_invalid", 200)
            return 200, {}, json.dumps({"data": {"publish_id": "v_inbox~v2.777", "upload_url": "https://open-upload.tiktokapis.com/up"}, "error": {"code": "ok"}}).encode()
        if url.startswith("https://open-upload.tiktokapis.com/"):
            return 201, {}, b""
        if url == tp.STATUS_FETCH_URL:
            return 200, {}, json.dumps({"data": {"status": "SEND_TO_USER_INBOX"}, "error": {"code": "ok"}}).encode()
        raise AssertionError(url)

    pub_id, final = tp.post_video(
        "black_liquidity", mp4, draft=True, state_dir=tmp_path / "tiktok", http_fn=vid_http, verify_creator=False
    )
    assert pub_id == "v_inbox~v2.777" and final["status"] == "SEND_TO_USER_INBOX"
    assert vid_refresh == 1

    # 3. post_photo: 401 -> refresh -> retry ok; second 401 fails without looping
    _write_tok(tmp_path)
    photo_refresh = 0

    def photo_http(method: str, url: str, headers: dict[str, str], body: bytes | None = None):
        nonlocal photo_refresh
        if url == tp.TOKEN_URL:
            photo_refresh += 1
            return _refresh_resp()
        if url == tp.CONTENT_INIT_URL:
            if headers.get("Authorization") == f"Bearer {OLD_ACCESS}":
                return _auth_fail("access_token_invalid", 401)
            return 200, {}, json.dumps({"data": {"publish_id": "p_inbox~v2.888"}, "error": {"code": "ok"}}).encode()
        if url == tp.STATUS_FETCH_URL:
            return 200, {}, json.dumps({"data": {"status": "SEND_TO_USER_INBOX"}, "error": {"code": "ok"}}).encode()
        raise AssertionError(url)

    p_id, p_final, n_img = tp.post_photo(
        "black_liquidity", [img], draft=True, state_dir=tmp_path / "tiktok",
        media_dir=tmp_path / "tiktok-media", http_fn=photo_http, verify_creator=False,
    )
    assert p_id == "p_inbox~v2.888" and p_final["status"] == "SEND_TO_USER_INBOX" and n_img == 1
    assert photo_refresh == 1

    # Persistent 401 after refresh stops after exactly 1 refresh (no loop)
    _write_tok(tmp_path)
    loop_refresh = 0

    def always_401(method: str, url: str, headers: dict[str, str], body: bytes | None = None):
        nonlocal loop_refresh
        if url == tp.TOKEN_URL:
            loop_refresh += 1
            return _refresh_resp()
        return _auth_fail("access_token_invalid", 401)

    with pytest.raises(tp.TikTokAPIError):
        tp.query_creator_info("black_liquidity", state_dir=tmp_path / "tiktok", http_fn=always_401)
    assert loop_refresh == 1


def test_bl_flow_manager_passes_called_by_flow_manager(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    seen: list[str] = []
    monkeypatch.setattr(bfm, "ensure_fresh_tiktok_token", lambda a, force=False: (True, "ok"))

    def fake_run(cmd, cwd=None, text=True, capture_output=True):
        seen.extend(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="publish_id: v_inbox~v2.999\nstatus: SEND_TO_USER_INBOX\n", stderr="")

    monkeypatch.setattr(bfm.subprocess, "run", fake_run)
    ok, pub_id, _ = bfm.upload_to_tiktok_draft("black_liquidity", tmp_path / "v.mp4", "cap")
    assert ok is True and pub_id == "v_inbox~v2.999"
    assert "--called-by-flow-manager" in seen
