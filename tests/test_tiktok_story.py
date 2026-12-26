"""Tests for tools/tiktok_story.py (fakes only: no TikTok API, no cards, no network)."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from tools import tiktok_story as ts


def _make_img(tmp_path: Path, name: str = "story.png") -> str:
    p = tmp_path / name
    p.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    return str(p)


def test_image_without_go_sends_nothing_and_writes_no_ledger(tmp_path: Path):
    img = _make_img(tmp_path)
    ledger = tmp_path / "ledger.jsonl"
    called = []

    res = ts.cmd_image(
        account="black_liquidity",
        images=[img],
        go=False,
        ledger_path=ledger,
        post_photo_fn=lambda *a, **kw: called.append((a, kw)),
    )
    assert res["sent"] is False
    assert res["mode"] == "MEDIA_UPLOAD"
    assert not called
    assert not ledger.exists()


def test_image_go_forces_draft_never_direct_post_and_caps_at_3(tmp_path: Path):
    img = _make_img(tmp_path)
    ledger = tmp_path / "ledger.jsonl"
    seen_draft = []

    def fake_post(account, images, *, title="", description="", draft=False):
        seen_draft.append(draft)
        return "pub-123", {"status": "SEND_TO_USER_INBOX"}, len(images)

    t0 = datetime(2026, 12, 25, 10, 0, tzinfo=timezone.utc)  # 17:00 TH
    for i in range(3):
        out = ts.cmd_image(
            account="black_liquidity",
            images=[img],
            go=True,
            ledger_path=ledger,
            post_photo_fn=fake_post,
            clock_fn=lambda: t0,
        )
        assert out["sent"] is True
        assert out["used_today"] == i + 1
    assert seen_draft == [True, True, True]

    # 4th on the same Thai day is refused
    with pytest.raises(ts.Refused, match="daily cap reached"):
        ts.cmd_image(
            account="black_liquidity",
            images=[img],
            go=True,
            ledger_path=ledger,
            post_photo_fn=fake_post,
            clock_fn=lambda: t0,
        )


def test_cap_flips_at_midnight_thai_time_not_utc(tmp_path: Path):
    img = _make_img(tmp_path)
    ledger = tmp_path / "ledger.jsonl"
    fake_post = lambda a, i, **kw: ("pub", {"status": "SEND_TO_USER_INBOX"}, 1)  # noqa: E731

    # 2026-12-25 16:59 UTC = 2026-12-25 23:59 TH (same Thai day)
    before = datetime(2026, 12, 25, 16, 59, tzinfo=timezone.utc)
    # 2026-12-25 17:00 UTC = 2026-12-26 00:00 TH (NEW Thai day, still same UTC date!)
    after = datetime(2026, 12, 25, 17, 0, tzinfo=timezone.utc)

    for _ in range(3):
        ts.cmd_image(account="black_liquidity", images=[img], go=True,
                     ledger_path=ledger, post_photo_fn=fake_post, clock_fn=lambda: before)

    # At 00:00 TH (17:00 UTC) cap resets even though UTC day has NOT changed
    out = ts.cmd_image(account="black_liquidity", images=[img], go=True,
                       ledger_path=ledger, post_photo_fn=fake_post, clock_fn=lambda: after)
    assert out["thai_day"] == "2026-12-26"
    assert out["used_today"] == 1


def test_api_error_still_counts_against_cap(tmp_path: Path):
    img = _make_img(tmp_path)
    ledger = tmp_path / "ledger.jsonl"
    t0 = datetime(2026, 12, 25, 10, 0, tzinfo=timezone.utc)

    def boom(*a, **kw):
        raise RuntimeError("network timeout")

    with pytest.raises(ts.Refused, match="counted against cap"):
        ts.cmd_image(account="black_liquidity", images=[img], go=True,
                     ledger_path=ledger, post_photo_fn=boom, clock_fn=lambda: t0)

    entries, day = ts.cmd_list(account="black_liquidity", ledger_path=ledger, clock_fn=lambda: t0)
    assert day == "2026-12-25"
    assert len(entries) == 1
    assert entries[0]["status"] == "unknown_error"


def test_broken_ledger_is_refused(tmp_path: Path):
    img = _make_img(tmp_path)
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("{not valid json\n", encoding="utf-8")

    with pytest.raises(ts.Refused, match="ledger corrupt"):
        ts.cmd_image(account="black_liquidity", images=[img], go=False, ledger_path=ledger)
    with pytest.raises(ts.Refused, match="ledger corrupt"):
        ts.cmd_list(account="black_liquidity", ledger_path=ledger)


def test_share_refuses_foreign_handle_and_raises_card_only_with_go(tmp_path: Path):
    ledger = tmp_path / "ledger.jsonl"
    called = []
    t0 = datetime(2026, 12, 25, 10, 0, tzinfo=timezone.utc)

    # Foreign handle refused
    with pytest.raises(ts.Refused, match="does not match account"):
        ts.cmd_share(
            account="black_liquidity",
            post_url="https://www.tiktok.com/@someone_else/video/1234567890",
            go=True,
            ledger_path=ledger,
            ask_fn=lambda *a: called.append(a) or {"id": "Q-1"},
            clock_fn=lambda: t0,
        )
    assert not called

    # Without --go: nothing raised
    plan = ts.cmd_share(
        account="black_liquidity",
        post_url="https://www.tiktok.com/@black_liquidity/video/1234567890",
        go=False,
        ledger_path=ledger,
        ask_fn=lambda *a: called.append(a) or {"id": "Q-1"},
        clock_fn=lambda: t0,
    )
    assert plan["card_raised"] is False
    assert not called

    # With --go: raises card and can be marked done
    out = ts.cmd_share(
        account="black_liquidity",
        post_url="https://www.tiktok.com/@black_liquidity/photo/1234567890",
        go=True,
        ledger_path=ledger,
        ask_fn=lambda *a: called.append(a) or {"id": "Q-test"},
        clock_fn=lambda: t0,
    )
    assert out["card_raised"] is True
    assert out["card_id"] == "Q-test"
    assert len(called) == 1

    done = ts.cmd_done(out["id"], ledger_path=ledger, clock_fn=lambda: t0)
    assert done["status"] == "done"
    entries, _ = ts.cmd_list(account="black_liquidity", ledger_path=ledger, clock_fn=lambda: t0)
    assert len(entries) == 1 and entries[0]["status"] == "done"


def test_a_failed_draft_is_not_reported_as_sent(tmp_path: Path):
    ledger = tmp_path / "ledger.jsonl"
    with pytest.raises(ts.Refused, match="FAILED"):
        ts.cmd_image(account="black_liquidity", images=[_make_img(tmp_path)], go=True, ledger_path=ledger,
                     post_photo_fn=lambda *a, **kw: ("pub", {"status": "FAILED"}, 1))
    entries, _ = ts.cmd_list(account="black_liquidity", ledger_path=ledger)
    assert [e["status"] for e in entries] == ["unknown_error"]


def test_a_user_who_cannot_write_may_look_but_not_send(tmp_path: Path):
    blocked = tmp_path / "file"
    blocked.write_text("")
    ledger = blocked / "ledger.jsonl"
    img = _make_img(tmp_path)
    assert ts.cmd_image(account="black_liquidity", images=[img], ledger_path=ledger)["sent"] is False
    with pytest.raises(ts.Refused, match="not writable"):
        ts.cmd_image(account="black_liquidity", images=[img], go=True, ledger_path=ledger,
                     post_photo_fn=lambda *a, **kw: pytest.fail("sent"))


def test_unverified_prefix_refused_before_ledger_write_and_verified_prefix_passes(tmp_path: Path):
    img = _make_img(tmp_path)
    ledger = tmp_path / "ledger.jsonl"
    cfg = tmp_path / "tiktok-story.yaml"
    cfg.write_text("verified_url_prefixes: []\n", encoding="utf-8")
    called = []

    plan = ts.cmd_image(
        account="black_liquidity",
        images=[img],
        go=False,
        ledger_path=ledger,
        config_path=cfg,
        media_base_url="https://terminal.mooniex.com/tiktok-media/",
    )
    assert plan["prefix_verified"] is False

    with pytest.raises(ts.Refused, match="media URL prefix is not verified"):
        ts.cmd_image(
            account="black_liquidity",
            images=[img],
            go=True,
            ledger_path=ledger,
            config_path=cfg,
            media_base_url="https://terminal.mooniex.com/tiktok-media/",
            post_photo_fn=lambda *a, **kw: called.append(1),
        )
    assert not called
    assert not ledger.exists()

    cfg.write_text(
        "verified_url_prefixes:\n  - https://terminal.mooniex.com/tiktok-media\n",
        encoding="utf-8",
    )
    ok = ts.cmd_image(
        account="black_liquidity",
        images=[img],
        go=True,
        ledger_path=ledger,
        config_path=cfg,
        media_base_url="https://terminal.mooniex.com/tiktok-media/",
        post_photo_fn=lambda *a, **kw: ("pub-ok", {"status": "SEND_TO_USER_INBOX"}, 1),
    )
    assert ok["prefix_verified"] is True
    assert ok["sent"] is True


def test_init_rejected_releases_slot_while_5xx_or_timeout_counts(tmp_path: Path):
    from tools import tiktok_post

    img = _make_img(tmp_path)
    ledger = tmp_path / "ledger.jsonl"
    t0 = datetime(2026, 12, 26, 10, 0, tzinfo=timezone.utc)

    for exc in (
        tiktok_post.TikTokUrlOwnershipError("code=url_ownership_unverified", status_code=403),
        tiktok_post.TikTokConfigError("missing token"),
        tiktok_post.TikTokAPIError("bad request", status_code=400),
    ):
        with pytest.raises(ts.Refused, match="slot released"):
            ts.cmd_image(
                account="black_liquidity",
                images=[img],
                go=True,
                ledger_path=ledger,
                post_photo_fn=lambda *a, _e=exc, **kw: (_ for _ in ()).throw(_e),
                clock_fn=lambda: t0,
            )

    rows = ts._read_ledger(ledger)
    assert ts._count_today(rows, "black_liquidity", "2026-12-26") == 0
    assert all(e["status"] == "init_rejected" for e in ts._collapse_entries(rows))

    # 5xx API error stays unknown_error and counts against cap
    with pytest.raises(ts.Refused, match="counted against cap"):
        ts.cmd_image(
            account="black_liquidity",
            images=[img],
            go=True,
            ledger_path=ledger,
            post_photo_fn=lambda *a, **kw: (_ for _ in ()).throw(
                tiktok_post.TikTokAPIError("upstream 502", status_code=502)
            ),
            clock_fn=lambda: t0,
        )
    assert ts._count_today(ts._read_ledger(ledger), "black_liquidity", "2026-12-26") == 1


def test_legacy_url_ownership_unverified_row_excluded_from_cap(tmp_path: Path):
    import json

    ledger = tmp_path / "ledger.jsonl"
    t0 = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
    ledger.write_text(
        "\n".join(
            [
                json.dumps({
                    "id": "story-20261226-0cc683",
                    "account": "black_liquidity",
                    "kind": "image",
                    "status": "reserved",
                    "ts": "2026-12-26T04:56:00+00:00",
                }),
                json.dumps({
                    "id": "story-20261226-0cc683",
                    "account": "black_liquidity",
                    "kind": "image",
                    "status": "unknown_error",
                    "error": "HTTP 403 code=url_ownership_unverified",
                    "ts": "2026-12-26T04:56:05+00:00",
                }),
            ]
        ) + "\n",
        encoding="utf-8",
    )
    assert ts._count_today(ts._read_ledger(ledger), "black_liquidity", "2026-12-26") == 0
    plan = ts.cmd_image(
        account="black_liquidity",
        images=[_make_img(tmp_path)],
        go=False,
        ledger_path=ledger,
        clock_fn=lambda: t0,
    )
    assert plan["used_today"] == 0
