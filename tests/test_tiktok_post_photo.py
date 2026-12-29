"""Unit tests for `tools/tiktok_post.py post-photo` (task-aad96acb).

Covers:
- Staging images into state/tiktok-media/<token>/NN.png (copy, never symlink;
  0755 dir / 0644 files; cleanup in finally on both success and failure; --keep)
- Request body shape for POST /v2/post/publish/content/init/ (media_type PHOTO,
  post_mode MEDIA_UPLOAD for --draft and DIRECT_POST otherwise, source_info with
  PULL_FROM_URL / photo_images / photo_cover_index, post_info with title / description)
- Status polling via POST /v2/post/publish/status/fetch/ and single-line JSON output
- Cap (35 images max) and bad-path refusals without staging or HTTP calls
- url_ownership_unverified (and similar) returning exit 3 without retrying
- Zero secrets leaked to stdout or stderr

No network calls are made; the HTTP layer is completely mocked.
"""
from __future__ import annotations

import json
import os
import stat
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from tools import tiktok_post as tp

FAKE_CLIENT_KEY = "aw_client_key_secret_111111"
FAKE_CLIENT_SECRET = "cs_client_secret_value_222222"
FAKE_ACCESS_TOKEN = "act.mypasakon_access_secret_444444"
FAKE_REFRESH_TOKEN = "rft.mypasakon_refresh_secret_555555"


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Isolate state/media dirs under tmp_path, set fake env vars, block real network."""
    state_dir = tmp_path / "tiktok"
    media_dir = tmp_path / "tiktok-media"
    state_dir.mkdir(parents=True, exist_ok=True)
    media_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("TIKTOK_CLIENT_KEY", FAKE_CLIENT_KEY)
    monkeypatch.setenv("TIKTOK_CLIENT_SECRET", FAKE_CLIENT_SECRET)
    monkeypatch.setenv("TIKTOK_STATE_DIR", str(state_dir))
    monkeypatch.setenv("TIKTOK_MEDIA_DIR", str(media_dir))
    monkeypatch.setattr(tp, "STATE_DIR", state_dir)
    monkeypatch.setattr(tp, "MEDIA_STAGE_DIR", media_dir)

    def _forbid_real_urlopen(*args, **kwargs):
        raise AssertionError("Real network call attempted in unit test!")

    monkeypatch.setattr(urllib.request, "urlopen", _forbid_real_urlopen)


def _write_tokens(tmp_path: Path, account: str = "mypasakon") -> Path:
    tok_file = tmp_path / "tiktok" / f"tokens-{account}.json"
    tp.write_json_0600(
        tok_file,
        {
            "account": account,
            "open_id": f"open_id_{account}_01",
            "access_token": FAKE_ACCESS_TOKEN,
            "refresh_token": FAKE_REFRESH_TOKEN,
        },
    )
    return tok_file


def _make_pngs(directory: Path, count: int) -> list[Path]:
    directory.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    for i in range(1, count + 1):
        p = directory / f"slide_{i:02d}.png"
        p.write_bytes(b"\x89PNG\r\n\x1a\n" + f"MYPASAKON_SLIDE_{i:02d}".encode("utf-8"))
        paths.append(p)
    return paths


def _assert_no_secrets(text: str) -> None:
    for secret in (
        FAKE_CLIENT_KEY,
        FAKE_CLIENT_SECRET,
        FAKE_ACCESS_TOKEN,
        FAKE_REFRESH_TOKEN,
    ):
        assert secret not in text, f"Secret leaked into output: {secret!r}"


# ── 1. Staging & cleanup ─────────────────────────────────────────────────────

@pytest.fixture(autouse=True)
def _mock_creator_handle_check(monkeypatch: pytest.MonkeyPatch) -> None:
    # Real creator_username mismatch refusal is tested in tests/test_coo_presend_guards.py.
    monkeypatch.setattr(
        tp,
        "verify_creator_account_match",
        lambda account, **_kw: {"creator_username": account},
    )


def test_stage_photo_images_copies_never_symlinks_and_sets_modes(tmp_path: Path):
    src_dir = tmp_path / "src"
    media_dir = tmp_path / "tiktok-media"
    pngs = _make_pngs(src_dir, 3)

    token_dir, urls = tp.stage_photo_images(
        pngs,
        base_url="https://terminal.mooniex.com/tiktok-media/",
        media_dir=media_dir,
    )

    assert token_dir.parent == media_dir
    assert token_dir.is_dir()
    # secrets.token_urlsafe(24) produces 32 URL-safe chars matching STATE_RE
    assert tp.STATE_RE.fullmatch(token_dir.name)
    assert len(token_dir.name) == 32
    if os.name != "nt":
        assert stat.S_IMODE(token_dir.stat().st_mode) == 0o755

    assert len(urls) == 3
    for idx, (src, url) in enumerate(zip(pngs, urls), start=1):
        expected_name = f"{idx:02d}.png"
        staged = token_dir / expected_name
        assert staged.exists()
        assert staged.is_file()
        assert not staged.is_symlink()
        assert staged.read_bytes() == src.read_bytes()
        if os.name != "nt":
            assert stat.S_IMODE(staged.stat().st_mode) == 0o644
        assert url == f"https://terminal.mooniex.com/tiktok-media/{token_dir.name}/{expected_name}"


def test_post_photo_stages_during_request_and_cleans_up_on_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    _write_tokens(tmp_path, "mypasakon")
    pngs = _make_pngs(tmp_path / "carousel", 4)
    media_dir = tmp_path / "tiktok-media"

    observed_during_init: dict[str, Any] = {}

    def fake_http(method: str, url: str, headers: dict[str, str], body: bytes | None = None):
        if url == tp.CONTENT_INIT_URL:
            token_dirs = [p for p in media_dir.iterdir() if p.is_dir()]
            assert len(token_dirs) == 1
            td = token_dirs[0]
            observed_during_init["token_dir"] = td
            observed_during_init["files"] = sorted(p.name for p in td.iterdir())
            for p in td.iterdir():
                assert not p.is_symlink()
                if os.name != "nt":
                    assert stat.S_IMODE(p.stat().st_mode) == 0o644
            if os.name != "nt":
                assert stat.S_IMODE(td.stat().st_mode) == 0o755
            return 200, {}, json.dumps({
                "data": {"publish_id": "p_pub_url~v2.1001"},
                "error": {"code": "ok", "message": "", "log_id": "log_ok_1"},
            }).encode("utf-8")
        if url == tp.STATUS_FETCH_URL:
            return 200, {}, json.dumps({
                "data": {"status": "SEND_TO_USER_INBOX"},
                "error": {"code": "ok", "message": ""},
            }).encode("utf-8")
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(tp, "_http_request", fake_http)
    monkeypatch.setattr(tp.time, "sleep", lambda _: None)

    rc = tp.main([
        "post-photo",
        "--account", "mypasakon",
        "--draft",
        "--called-by-flow-manager",
        "--images", *[str(p) for p in pngs],
        "--poll-interval", "0.01",
    ])
    assert rc == 0
    assert observed_during_init["files"] == ["01.png", "02.png", "03.png", "04.png"]
    # Cleanup in finally must remove the token directory
    assert not observed_during_init["token_dir"].exists()
    assert list(media_dir.iterdir()) == []

    captured = capsys.readouterr()
    _assert_no_secrets(captured.out)
    _assert_no_secrets(captured.err)


def test_post_photo_cleans_up_staged_dir_on_http_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    _write_tokens(tmp_path, "mypasakon")
    pngs = _make_pngs(tmp_path / "carousel", 2)
    media_dir = tmp_path / "tiktok-media"

    seen_dirs: list[Path] = []

    def fake_http(method: str, url: str, headers: dict[str, str], body: bytes | None = None):
        seen_dirs.extend(p for p in media_dir.iterdir() if p.is_dir())
        return 500, {}, json.dumps({
            "error": {
                "code": "internal_error",
                "message": f"upstream failed for {FAKE_ACCESS_TOKEN}",
                "log_id": "log_500",
            }
        }).encode("utf-8")

    monkeypatch.setattr(tp, "_http_request", fake_http)

    rc = tp.main([
        "post-photo",
        "--account", "mypasakon",
        "--draft",
        "--called-by-flow-manager",
        "--images", *[str(p) for p in pngs],
    ])
    assert rc == 1
    assert len(seen_dirs) == 1
    assert not seen_dirs[0].exists()
    assert list(media_dir.iterdir()) == []

    captured = capsys.readouterr()
    _assert_no_secrets(captured.out)
    _assert_no_secrets(captured.err)
    assert "[REDACTED]" in captured.err


def test_post_photo_keep_flag_preserves_staged_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _write_tokens(tmp_path, "mypasakon")
    pngs = _make_pngs(tmp_path / "carousel", 2)
    media_dir = tmp_path / "tiktok-media"

    def fake_http(method: str, url: str, headers: dict[str, str], body: bytes | None = None):
        if url == tp.CONTENT_INIT_URL:
            return 200, {}, json.dumps({
                "data": {"publish_id": "p_pub_url~v2.keep"},
                "error": {"code": "ok", "message": ""},
            }).encode("utf-8")
        if url == tp.STATUS_FETCH_URL:
            return 200, {}, json.dumps({
                "data": {"status": "SEND_TO_USER_INBOX"},
                "error": {"code": "ok", "message": ""},
            }).encode("utf-8")
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(tp, "_http_request", fake_http)

    rc = tp.main([
        "post-photo",
        "--account", "mypasakon",
        "--draft",
        "--called-by-flow-manager",
        "--keep",
        "--images", *[str(p) for p in pngs],
    ])
    assert rc == 0
    remaining = [p for p in media_dir.iterdir() if p.is_dir()]
    assert len(remaining) == 1
    assert sorted(p.name for p in remaining[0].iterdir()) == ["01.png", "02.png"]


# ── 2. Request body shape, polling, and single-line JSON output ──────────────

def test_post_photo_draft_request_body_shape_polling_and_json_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    _write_tokens(tmp_path, "mypasakon")
    pngs = _make_pngs(tmp_path / "2026-12-05-mypasakon-qml-carousel", 9)
    desc_text = "สรุป QML 9 สไลด์\nอ่านจบเข้าใจทันที\n#MYPASAKON #เทรดทอง #QML"
    desc_file = tmp_path / "description.txt"
    desc_file.write_text(desc_text + "\n", encoding="utf-8")

    publish_id = "p_pub_url~v2.99887766"
    status_seq = ["PROCESSING_DOWNLOAD", "SEND_TO_USER_INBOX"]
    init_calls: list[tuple[dict[str, str], dict[str, Any]]] = []
    status_calls: list[dict[str, Any]] = []

    def fake_http(method: str, url: str, headers: dict[str, str], body: bytes | None = None):
        if url == tp.CONTENT_INIT_URL:
            assert method == "POST"
            assert headers["Authorization"] == f"Bearer {FAKE_ACCESS_TOKEN}"
            assert headers["Content-Type"] == "application/json; charset=UTF-8"
            parsed = json.loads((body or b"{}").decode("utf-8"))
            init_calls.append((headers, parsed))
            return 200, {}, json.dumps({
                "data": {"publish_id": publish_id},
                "error": {"code": "ok", "message": "", "log_id": "init_photo_1"},
            }).encode("utf-8")
        if url == tp.STATUS_FETCH_URL:
            assert method == "POST"
            assert headers["Authorization"] == f"Bearer {FAKE_ACCESS_TOKEN}"
            req = json.loads((body or b"{}").decode("utf-8"))
            status_calls.append(req)
            st = status_seq.pop(0)
            return 200, {}, json.dumps({
                "data": {"status": st, "fail_reason": ""},
                "error": {"code": "ok", "message": ""},
            }).encode("utf-8")
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(tp, "_http_request", fake_http)
    monkeypatch.setattr(tp.time, "sleep", lambda _: None)

    rc = tp.main([
        "post-photo",
        "--account", "mypasakon",
        "--draft",
        "--called-by-flow-manager",
        "--images", *[str(p) for p in pngs],
        "--title", "QML Setup 9 Slides",
        "--description-file", str(desc_file),
        "--cover-index", "2",
        "--base-url", "https://terminal.mooniex.com/tiktok-media/",
        "--poll-interval", "0.01",
    ])
    assert rc == 0

    assert len(init_calls) == 1
    _, req_body = init_calls[0]
    assert req_body["media_type"] == "PHOTO"
    assert req_body["post_mode"] == "MEDIA_UPLOAD"
    assert req_body["post_info"] == {
        "title": "QML Setup 9 Slides",
        "description": desc_text,
    }
    source_info = req_body["source_info"]
    assert source_info["source"] == "PULL_FROM_URL"
    assert source_info["photo_cover_index"] == 2
    photo_urls = source_info["photo_images"]
    assert len(photo_urls) == 9
    # All URLs share one random token prefix under base_url and end in 01.png..09.png
    prefix_prefix = "https://terminal.mooniex.com/tiktok-media/"
    tokens = set()
    for idx, u in enumerate(photo_urls, start=1):
        assert u.startswith(prefix_prefix)
        rel = u[len(prefix_prefix):]
        tok, fname = rel.split("/", 1)
        tokens.add(tok)
        assert fname == f"{idx:02d}.png"
    assert len(tokens) == 1
    assert tp.STATE_RE.fullmatch(next(iter(tokens)))

    # Polling ran through PROCESSING_DOWNLOAD -> SEND_TO_USER_INBOX
    assert status_calls == [{"publish_id": publish_id}, {"publish_id": publish_id}]

    # Output is exactly one JSON line with publish_id, status, n_images
    captured = capsys.readouterr()
    _assert_no_secrets(captured.out)
    _assert_no_secrets(captured.err)
    out_lines = [ln for ln in captured.out.splitlines() if ln.strip()]
    assert len(out_lines) == 1
    parsed_out = json.loads(out_lines[0])
    assert parsed_out == {
        "publish_id": publish_id,
        "status": "SEND_TO_USER_INBOX",
        "n_images": 9,
    }


def test_post_photo_direct_post_mode_and_failed_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    _write_tokens(tmp_path, "mypasakon")
    pngs = _make_pngs(tmp_path / "direct", 2)

    init_bodies: list[dict[str, Any]] = []

    def fake_http(method: str, url: str, headers: dict[str, str], body: bytes | None = None):
        if url == tp.CONTENT_INIT_URL:
            init_bodies.append(json.loads((body or b"{}").decode("utf-8")))
            return 200, {}, json.dumps({
                "data": {"publish_id": "p_pub_direct~v2.1"},
                "error": {"code": "ok", "message": ""},
            }).encode("utf-8")
        if url == tp.STATUS_FETCH_URL:
            return 200, {}, json.dumps({
                "data": {"status": "FAILED", "fail_reason": "photo_pull_failed"},
                "error": {"code": "ok", "message": ""},
            }).encode("utf-8")
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(tp, "_http_request", fake_http)

    rc = tp.main([
        "post-photo",
        "--account", "mypasakon",
        "--images", *[str(p) for p in pngs],
        "--title", "Direct Test",
    ])
    assert rc == 1
    assert len(init_bodies) == 1
    assert init_bodies[0]["post_mode"] == "DIRECT_POST"
    assert init_bodies[0]["media_type"] == "PHOTO"
    assert init_bodies[0]["post_info"]["privacy_level"] == "SELF_ONLY"
    assert init_bodies[0]["post_info"]["disable_comment"] is False

    captured = capsys.readouterr()
    _assert_no_secrets(captured.out)
    _assert_no_secrets(captured.err)
    parsed_out = json.loads(captured.out.strip())
    assert parsed_out == {
        "publish_id": "p_pub_direct~v2.1",
        "status": "FAILED",
        "n_images": 2,
    }


# ── 3. Cap (35 images) and bad-path refusals ─────────────────────────────────

def test_post_photo_allows_exact_cap_of_35_images(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    _write_tokens(tmp_path, "mypasakon")
    pngs = _make_pngs(tmp_path / "max35", 35)
    seen_counts: list[int] = []

    def fake_http(method: str, url: str, headers: dict[str, str], body: bytes | None = None):
        if url == tp.CONTENT_INIT_URL:
            parsed = json.loads((body or b"{}").decode("utf-8"))
            imgs = parsed["source_info"]["photo_images"]
            seen_counts.append(len(imgs))
            assert imgs[0].endswith("/01.png")
            assert imgs[34].endswith("/35.png")
            return 200, {}, json.dumps({
                "data": {"publish_id": "p_pub_35~v2.1"},
                "error": {"code": "ok", "message": ""},
            }).encode("utf-8")
        if url == tp.STATUS_FETCH_URL:
            return 200, {}, json.dumps({
                "data": {"status": "SEND_TO_USER_INBOX"},
                "error": {"code": "ok", "message": ""},
            }).encode("utf-8")
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(tp, "_http_request", fake_http)

    rc = tp.main([
        "post-photo",
        "--account", "mypasakon",
        "--draft",
        "--called-by-flow-manager",
        "--images", *[str(p) for p in pngs],
    ])
    assert rc == 0
    assert seen_counts == [35]
    out = json.loads(capsys.readouterr().out.strip())
    assert out == {"publish_id": "p_pub_35~v2.1", "status": "SEND_TO_USER_INBOX", "n_images": 35}


def test_post_photo_refuses_over_35_images(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    _write_tokens(tmp_path, "mypasakon")
    pngs = _make_pngs(tmp_path / "over35", 36)
    media_dir = tmp_path / "tiktok-media"

    def fail_if_called(*args, **kwargs):
        raise AssertionError("HTTP must not be called when image cap is exceeded")

    monkeypatch.setattr(tp, "_http_request", fail_if_called)

    rc = tp.main([
        "post-photo",
        "--account", "mypasakon",
        "--draft",
        "--called-by-flow-manager",
        "--images", *[str(p) for p in pngs],
    ])
    assert rc == 1
    assert list(media_dir.iterdir()) == []
    captured = capsys.readouterr()
    assert "35" in captured.err


def test_post_photo_refuses_bad_paths_and_invalid_options(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    _write_tokens(tmp_path, "mypasakon")
    media_dir = tmp_path / "tiktok-media"
    good_pngs = _make_pngs(tmp_path / "good", 2)

    missing_png = tmp_path / "does_not_exist.png"
    sub_dir = tmp_path / "a_directory.png"
    sub_dir.mkdir()
    txt_file = tmp_path / "not_an_image.txt"
    txt_file.write_text("hello", encoding="utf-8")
    empty_png = tmp_path / "empty.png"
    empty_png.write_bytes(b"")
    missing_desc = tmp_path / "no_desc.txt"
    dir_desc = tmp_path / "desc_dir"
    dir_desc.mkdir()

    def fail_if_called(*args, **kwargs):
        raise AssertionError("HTTP must not be called on invalid inputs")

    monkeypatch.setattr(tp, "_http_request", fail_if_called)

    bad_invocations = [
        # Missing file
        ["post-photo", "--account", "mypasakon", "--draft", "--images", str(missing_png)],
        # Directory instead of file
        ["post-photo", "--account", "mypasakon", "--draft", "--images", str(sub_dir)],
        # Unsupported extension
        ["post-photo", "--account", "mypasakon", "--draft", "--images", str(txt_file)],
        # Empty 0-byte image
        ["post-photo", "--account", "mypasakon", "--draft", "--images", str(empty_png)],
        # Mixed good + bad path must refuse before staging
        ["post-photo", "--account", "mypasakon", "--draft", "--images", str(good_pngs[0]), str(missing_png)],
        # Out-of-bounds cover-index (too high)
        ["post-photo", "--account", "mypasakon", "--draft", "--images", str(good_pngs[0]), "--cover-index", "1"],
        # Out-of-bounds cover-index (negative)
        ["post-photo", "--account", "mypasakon", "--draft", "--images", str(good_pngs[0]), "--cover-index", "-1"],
        # Non-HTTPS base URL
        [
            "post-photo", "--account", "mypasakon", "--draft", "--called-by-flow-manager",
            "--images", str(good_pngs[0]),
            "--base-url", "http://terminal.mooniex.com/tiktok-media",
        ],
        # Missing description file
        [
            "post-photo", "--account", "mypasakon", "--draft", "--called-by-flow-manager",
            "--images", str(good_pngs[0]),
            "--description-file", str(missing_desc),
        ],
        # Directory as description file
        [
            "post-photo", "--account", "mypasakon", "--draft", "--called-by-flow-manager",
            "--images", str(good_pngs[0]),
            "--description-file", str(dir_desc),
        ],
    ]

    for argv in bad_invocations:
        rc = tp.main(argv)
        assert rc == 1, f"Expected exit 1 for argv={argv}"
        captured = capsys.readouterr()
        assert captured.err.strip(), f"Expected error message on stderr for argv={argv}"
        _assert_no_secrets(captured.out)
        _assert_no_secrets(captured.err)
        assert list(media_dir.iterdir()) == [], f"Staging dir leaked for argv={argv}"


# ── 4. Unverified URL prefix -> exit 3, no retry, clean up ───────────────────

def test_post_photo_url_ownership_unverified_exits_3_without_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    _write_tokens(tmp_path, "mypasakon")
    pngs = _make_pngs(tmp_path / "unverified", 3)
    media_dir = tmp_path / "tiktok-media"

    call_count = {"n": 0}

    def fake_http(method: str, url: str, headers: dict[str, str], body: bytes | None = None):
        call_count["n"] += 1
        assert url == tp.CONTENT_INIT_URL
        return 400, {}, json.dumps({
            "error": {
                "code": "url_ownership_unverified",
                "message": f"URL ownership is not verified (token={FAKE_ACCESS_TOKEN})",
                "log_id": "log_unverified_1",
            }
        }).encode("utf-8")

    monkeypatch.setattr(tp, "_http_request", fake_http)

    rc = tp.main([
        "post-photo",
        "--account", "mypasakon",
        "--draft",
        "--called-by-flow-manager",
        "--images", *[str(p) for p in pngs],
    ])
    assert rc == 3
    assert call_count["n"] == 1
    assert list(media_dir.iterdir()) == []

    captured = capsys.readouterr()
    assert captured.out == ""
    _assert_no_secrets(captured.err)
    assert "[REDACTED]" in captured.err
    err_lower = captured.err.lower()
    assert "prefix" in err_lower and "verif" in err_lower


@pytest.mark.parametrize(
    "error_code,error_msg",
    [
        ("url_prefix_unverified", "prefix not verified"),
        ("domain_unverified", "domain not verified"),
        ("invalid_param", "The URL prefix ownership is not verified"),
    ],
)
def test_post_photo_similar_unverified_prefix_errors_exit_3(
    error_code: str,
    error_msg: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    _write_tokens(tmp_path, "mypasakon")
    pngs = _make_pngs(tmp_path / "unverified_variant", 1)
    calls = {"n": 0}

    def fake_http(method: str, url: str, headers: dict[str, str], body: bytes | None = None):
        calls["n"] += 1
        return 403, {}, json.dumps({
            "error": {"code": error_code, "message": error_msg, "log_id": "log_v"}
        }).encode("utf-8")

    monkeypatch.setattr(tp, "_http_request", fake_http)

    rc = tp.main([
        "post-photo",
        "--account", "mypasakon",
        "--draft",
        "--called-by-flow-manager",
        "--images", *[str(p) for p in pngs],
    ])
    assert rc == 3
    assert calls["n"] == 1
    captured = capsys.readouterr()
    assert "prefix" in captured.err.lower()
    _assert_no_secrets(captured.err)


def test_post_photo_status_fetch_unverified_fail_reason_exits_3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    _write_tokens(tmp_path, "mypasakon")
    pngs = _make_pngs(tmp_path / "unverified_status", 2)
    media_dir = tmp_path / "tiktok-media"

    def fake_http(method: str, url: str, headers: dict[str, str], body: bytes | None = None):
        if url == tp.CONTENT_INIT_URL:
            return 200, {}, json.dumps({
                "data": {"publish_id": "p_pub_url~v2.st3"},
                "error": {"code": "ok", "message": ""},
            }).encode("utf-8")
        if url == tp.STATUS_FETCH_URL:
            return 200, {}, json.dumps({
                "data": {"status": "FAILED", "fail_reason": "url_ownership_unverified"},
                "error": {"code": "ok", "message": ""},
            }).encode("utf-8")
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(tp, "_http_request", fake_http)

    rc = tp.main([
        "post-photo",
        "--account", "mypasakon",
        "--draft",
        "--called-by-flow-manager",
        "--images", *[str(p) for p in pngs],
    ])
    assert rc == 3
    assert list(media_dir.iterdir()) == []
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "prefix" in captured.err.lower()
    _assert_no_secrets(captured.err)
