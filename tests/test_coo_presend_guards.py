"""Offline tests for COO ranked P1-P3 pre-send guards and zero-PII lib/send_incidents.py."""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import subprocess
from typing import Any

import pytest

from lib import send_incidents
from tools import tiktok_post, tiktok_story


def test_send_incident_zero_pii_and_0600_pause_cycle(tmp_path: Path) -> None:
    inc = send_incidents.record_send_incident(
        pipe_id="winbox-line-send",
        channel="line_openchat:mooniex_vip",
        kind="wrong_recipient_refused",
        expected_target_tag="mooniex_vip",
        actual_target_tag="Somchai Secret 0812345678 somchai@example.com",
        state_dir=tmp_path,
        pause_pipe=True,
    )
    assert inc["cause"] is None
    assert inc["actual_target_tag"] == "unrecognized_target"
    inc_path = tmp_path / "incidents.jsonl"
    paused_path = tmp_path / "paused_pipes.json"
    raw = inc_path.read_text(encoding="utf-8")
    assert "Somchai" not in raw
    assert "0812345678" not in raw
    assert "somchai@example.com" not in raw
    assert stat.S_IMODE(os.stat(inc_path).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(paused_path).st_mode) == 0o600

    assert send_incidents.is_pipe_paused("winbox-line-send", state_dir=tmp_path) is True
    assert send_incidents._cli(["check-paused", "--pipe", "winbox-line-send", "--state-dir", str(tmp_path)]) == 4
    assert send_incidents.clear_pipe_pause("winbox-line-send", state_dir=tmp_path) is True
    assert send_incidents.is_pipe_paused("winbox-line-send", state_dir=tmp_path) is False
    assert send_incidents._cli(["check-paused", "--pipe", "winbox-line-send", "--state-dir", str(tmp_path)]) == 0


def test_p1_line_room_allowlist_guard(tmp_path: Path) -> None:
    ok, msg = send_incidents.verify_line_room_match(
        expected_room="mooniex_vip",
        observed_peek="OK room=MoonieX VIP (1234)",
        state_dir=tmp_path,
    )
    assert ok is True
    assert msg == "ok:mooniex_vip"
    assert not (tmp_path / "incidents.jsonl").exists()

    # Wrong room (personal Thai chat name) MUST refuse, sanitize to zero-PII, and pause pipe.
    ok2, msg2 = send_incidents.verify_line_room_match(
        expected_room="mooniex_vip",
        observed_peek="OK room=ลูกค้าวีไอพี ส่วนตัว",
        state_dir=tmp_path,
    )
    assert ok2 is False
    assert "mismatch" in msg2
    assert send_incidents.is_pipe_paused("winbox-line-send", state_dir=tmp_path) is True
    rows = [json.loads(l) for l in (tmp_path / "incidents.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 1
    assert rows[0]["kind"] == "wrong_recipient_refused"
    assert "ลูกค้า" not in json.dumps(rows[0], ensure_ascii=False)

    # Unlisted expected room is refused unless allow_custom=True.
    ok3, _ = send_incidents.verify_line_room_match(
        expected_room="random_room",
        observed_peek="OK random_room",
        state_dir=tmp_path / "u",
    )
    assert ok3 is False

    # Bash syntax check for winbox-line-send.sh.
    script = Path(__file__).resolve().parents[1] / "scripts" / "winbox-line-send.sh"
    res = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stderr


def test_p2_tiktok_post_video_refuses_creator_username_mismatch(tmp_path: Path) -> None:
    state_dir = tmp_path / "tt_state"
    state_dir.mkdir()
    (state_dir / "tokens-black_liquidity.json").write_text(
        json.dumps({"access_token": "tok-abc", "refresh_token": "ref-xyz"}),
        encoding="utf-8",
    )
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"0" * 1024)
    inc_dir = tmp_path / "inc"
    called_urls: list[str] = []

    def fake_http(method: str, url: str, _headers: Any, _body: Any) -> tuple[int, dict[str, str], bytes]:
        called_urls.append(url)
        if "creator_info/query" in url:
            return (
                200,
                {},
                json.dumps({"data": {"creator_username": "@wrong_account"}, "error": {"code": "ok"}}).encode(),
            )
        raise AssertionError(f"Upload endpoint must NOT be called on mismatch: {url}")

    with pytest.raises(tiktok_post.TikTokAPIError, match="creator_username mismatch"):
        tiktok_post.post_video(
            "black_liquidity",
            clip,
            caption="hi",
            draft=True,
            state_dir=state_dir,
            http_fn=fake_http,
            verify_creator=True,
            incident_state_dir=inc_dir,
        )
    assert len(called_urls) == 1
    assert "creator_info/query" in called_urls[0]
    assert send_incidents.is_pipe_paused("tiktok_post", state_dir=inc_dir) is True


def test_p2_tiktok_post_photo_refuses_creator_username_mismatch(tmp_path: Path) -> None:
    state_dir = tmp_path / "tt_state"
    state_dir.mkdir()
    (state_dir / "tokens-mypasakon.json").write_text(
        json.dumps({"access_token": "tok-abc", "refresh_token": "ref-xyz"}),
        encoding="utf-8",
    )
    img = tmp_path / "img.jpg"
    img.write_bytes(b"\xff\xd8\xff\xe0" + b"0" * 64)
    inc_dir = tmp_path / "inc"
    called_urls: list[str] = []

    def fake_http(method: str, url: str, _headers: Any, _body: Any) -> tuple[int, dict[str, str], bytes]:
        called_urls.append(url)
        return (
            200,
            {},
            json.dumps({"data": {"creator_username": "black_liquidity"}, "error": {"code": "ok"}}).encode(),
        )

    with pytest.raises(tiktok_post.TikTokAPIError, match="creator_username mismatch"):
        tiktok_post.post_photo(
            "mypasakon",
            [img],
            title="test",
            description="desc",
            draft=True,
            state_dir=state_dir,
            media_dir=tmp_path / "media",
            http_fn=fake_http,
            verify_creator=True,
            incident_state_dir=inc_dir,
        )
    assert len(called_urls) == 1
    assert "creator_info/query" in called_urls[0]
    assert send_incidents.is_pipe_paused("tiktok_post", state_dir=inc_dir) is True


def test_p2_tiktok_handle_match_accepts_case_and_at_prefix(tmp_path: Path) -> None:
    ok, msg = send_incidents.verify_tiktok_creator_handle(
        account="black_liquidity",
        returned_username="@Black_Liquidity",
        state_dir=tmp_path,
    )
    assert ok is True
    assert msg == "ok:black_liquidity"


def test_p2_tiktok_story_refuses_when_pipe_paused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ORG_SEND_INCIDENTS_DIR", str(tmp_path / "inc"))
    send_incidents.record_send_incident(
        pipe_id="tiktok_story",
        channel="tiktok:black_liquidity",
        kind="wrong_recipient_refused",
        expected_target_tag="black_liquidity",
        actual_target_tag="wrong_acct",
        state_dir=tmp_path / "inc",
        pause_pipe=True,
    )
    img = tmp_path / "s.jpg"
    img.write_bytes(b"\xff\xd8\xff\xe0" + b"0" * 64)
    called = False

    def fake_post_photo(*_a: Any, **_kw: Any) -> Any:
        nonlocal called
        called = True
        return ("pub", {"status": "SEND_TO_USER_INBOX"}, 1)

    with pytest.raises(tiktok_story.Refused, match="paused"):
        tiktok_story.cmd_image(
            account="black_liquidity",
            images=[str(img)],
            title="t",
            description="d",
            go=True,
            ledger_path=tmp_path / "story.jsonl",
            post_photo_fn=fake_post_photo,
        )
    assert called is False


def test_p3_comment_target_lock_refuses_mismatches(tmp_path: Path) -> None:
    ok, _ = send_incidents.verify_comment_target(
        expected_comment_id="77001",
        expected_item_id="88001",
        expected_author="@trader_a",
        live_comment_id="77001",
        live_item_id="88001",
        live_author="trader_a",
        state_dir=tmp_path,
    )
    assert ok is True

    for field, kwargs in (
        ("comment_id", {"live_comment_id": "77999", "live_item_id": "88001", "live_author": "trader_a"}),
        ("item_id", {"live_comment_id": "77001", "live_item_id": "88999", "live_author": "trader_a"}),
        ("author", {"live_comment_id": "77001", "live_item_id": "88001", "live_author": "trader_b"}),
    ):
        inc_dir = tmp_path / field
        bad_ok, msg = send_incidents.verify_comment_target(
            expected_comment_id="77001",
            expected_item_id="88001",
            expected_author="trader_a",
            state_dir=inc_dir,
            **kwargs,
        )
        assert bad_ok is False
        assert field in msg
        assert send_incidents.is_pipe_paused("bl_comment_reply", state_dir=inc_dir) is True
        row = json.loads((inc_dir / "incidents.jsonl").read_text(encoding="utf-8").splitlines()[0])
        assert row["kind"] == "wrong_recipient_refused"
        assert "trader_b" not in json.dumps(row)
