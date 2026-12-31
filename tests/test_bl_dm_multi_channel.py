"""Offline tests for multi-channel settings and isolation in `tools/bl_dm`."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tools.bl_dm import cli
from tools.bl_dm.browser import (
    DEFAULT_CDP,
    DEFAULT_HOME_LOCK_KEY,
    DEFAULT_STATE_DIR,
    BlDmBrowser,
    EXIT_ERROR,
    EXIT_OK,
    DmMessage,
    ThreadState,
    home_lock_key_for,
)
from tools.bl_dm.channel import (
    BLACK_LIQUIDITY_CHANNEL,
    BL_CLIP_TITLE_EXNESS,
    BL_CLIP_TITLE_XM,
    BL_TUTORIAL_VIDEO_EXNESS,
    BL_TUTORIAL_VIDEO_XM,
    BL_TUTORIAL_VIDEO_XM_PAYOUT,
    CHANNELS,
    DEFAULT_CHANNEL_SLUG,
    DEFAULT_CONFIG_PATH,
    DEFAULT_LEDGER_FILENAME,
    ChannelSettings,
    TutorialLink,
    UnknownChannelError,
    resolve_channel,
)
from tools.bl_dm.ledger import DMLedger


def _make_fake_channel(tmp_path: Path, *, with_links: bool = True) -> ChannelSettings:
    tmp_path.mkdir(parents=True, exist_ok=True)
    cfg = tmp_path / "fake-channel.yaml"
    cfg.write_text(
        "version: 1\n"
        "default_threshold: 0.78\n"
        "intents:\n"
        "  rebate:\n"
        "    keywords: [\"rebate\"]\n"
        "    defense_reply: \"fake reply\"\n",
        encoding="utf-8",
    )
    state_dir = tmp_path / "fake-state"
    links: dict[str, TutorialLink] = {}
    if with_links:
        links = {
            "exness": TutorialLink(
                url="https://www.tiktok.com/@fake_acct/video/1111111111111111111",
                title="Fake Exness Guide",
            ),
            "xm": TutorialLink(
                url="https://www.tiktok.com/@fake_acct/video/2222222222222222222",
                title="Fake XM Guide",
            ),
        }
    return ChannelSettings(
        slug="fake_acct",
        self_handle="fake_acct",
        cdp_url="http://127.0.0.1:9299",
        cdp_port=9299,
        home_lock_key="home:contabo:9299",
        config_path=cfg,
        state_dir=state_dir,
        ledger_filename="fake_dm.sqlite3",
        account_slug="fake-dm",
        tutorial_links=links,
    )


def test_default_channel_matches_black_liquidity_today() -> None:
    for arg in (None, "", "black_liquidity", " BLACK_LIQUIDITY "):
        ch = resolve_channel(arg)
        assert ch is BLACK_LIQUIDITY_CHANNEL
        assert ch.slug == DEFAULT_CHANNEL_SLUG == "black_liquidity"
        assert ch.self_handle == "black_liquidity"
        assert ch.cdp_url == DEFAULT_CDP == "http://127.0.0.1:9282"
        assert ch.cdp_port == 9282
        assert ch.home_lock_key == DEFAULT_HOME_LOCK_KEY == "home:contabo:9282"
        assert ch.config_path == DEFAULT_CONFIG_PATH
        assert ch.state_dir == DEFAULT_STATE_DIR == Path("/opt/MoonieXHQ/Work/bl-dm/state")
        assert ch.ledger_filename == DEFAULT_LEDGER_FILENAME == "bl_dm.sqlite3"
        assert ch.ledger_path == Path("/opt/MoonieXHQ/Work/bl-dm/state/bl_dm.sqlite3")
        assert ch.account_slug == "bl-dm"
        assert ch.lock_purpose_prefix == "bl_dm"

    browser = BlDmBrowser()
    assert browser.cdp_url == "http://127.0.0.1:9282"
    assert browser.home_lock_key == "home:contabo:9282"
    assert browser.self_handle == "black_liquidity"
    assert browser.state_dir == Path("/opt/MoonieXHQ/Work/bl-dm/state")
    assert browser.lock_purpose == "bl_dm"

    assert cli._select_tutorial_video_url("exness", "stage3_exness", ["exness"]) == (
        BL_TUTORIAL_VIDEO_EXNESS,
        BL_CLIP_TITLE_EXNESS,
    )
    assert cli._select_tutorial_video_url("xm", "stage3_xm", ["898DY"]) == (
        BL_TUTORIAL_VIDEO_XM,
        BL_CLIP_TITLE_XM,
    )
    url, _title = cli._select_tutorial_video_url("xm", "kb_payout_channel", ["โอน"])
    assert url == BL_TUTORIAL_VIDEO_XM_PAYOUT


def test_default_cli_report_uses_bl_ledger_filename(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli.main(["report", "--state-dir", str(tmp_path)])
    assert rc == EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert "funnel" in payload or "conversations" in payload or isinstance(payload, dict)
    assert (tmp_path / "bl_dm.sqlite3").is_file()


def test_fake_channel_isolated_browser_lock_and_links(tmp_path: Path) -> None:
    fake = _make_fake_channel(tmp_path, with_links=True)
    browser = BlDmBrowser(channel=fake)
    assert browser.cdp_url == "http://127.0.0.1:9299"
    assert browser.home_lock_key == "home:contabo:9299"
    assert browser.self_handle == "fake_acct"
    assert browser.state_dir == tmp_path / "fake-state"
    assert browser.lock_purpose == "fake_acct_dm"
    assert home_lock_key_for(channel=fake) == "home:contabo:9299"

    assert cli._select_tutorial_video_url("exness", "stage3_exness", ["exness"], channel=fake) == (
        "https://www.tiktok.com/@fake_acct/video/1111111111111111111",
        "Fake Exness Guide",
    )
    assert cli._select_tutorial_video_url("xm", "stage3_xm", ["xm"], channel=fake) == (
        "https://www.tiktok.com/@fake_acct/video/2222222222222222222",
        "Fake XM Guide",
    )
    # Missing link key must NOT fall back to black_liquidity's URL.
    assert cli._select_tutorial_video_url("xm", "kb_payout_channel", ["โอน"], channel=fake) == ("", "")

    empty = _make_fake_channel(tmp_path / "empty", with_links=False)
    assert cli._select_tutorial_video_url("exness", "stage3_exness", ["exness"], channel=empty) == ("", "")
    assert cli._select_tutorial_video_url("xm", "stage3_xm", ["xm"], channel=empty) == ("", "")


def test_fake_channel_isolated_ledger_and_cli(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = _make_fake_channel(tmp_path, with_links=True)
    monkeypatch.setitem(CHANNELS, fake.slug, fake)

    # Report via --channel must create fake_dm.sqlite3 in fake.state_dir and NOT touch bl_dm.sqlite3.
    rc = cli.main(["report", "--channel", fake.slug])
    assert rc == EXIT_OK
    _ = json.loads(capsys.readouterr().out)
    assert (fake.state_dir / "fake_dm.sqlite3").is_file()
    assert not (fake.state_dir / "bl_dm.sqlite3").exists()

    # Defense-test via --channel uses fake.config_path only.
    rc2 = cli.main(["defense-test", "--channel", fake.slug, "rebate"])
    assert rc2 == EXIT_OK
    out = json.loads(capsys.readouterr().out)
    assert out["reply_text"] == "fake reply"

    # Separate DMLedger instances do not share rows.
    bl_dir = tmp_path / "bl-state"
    with DMLedger(bl_dir, ledger_filename=BLACK_LIQUIDITY_CHANNEL.ledger_filename) as bl_ledger:
        bl_ledger.upsert_conversation("bl_user", stage="commented")
    with DMLedger(fake.state_dir, ledger_filename=fake.ledger_filename) as fake_ledger:
        assert fake_ledger.get_conversation(user_handle="bl_user") is None
        fake_ledger.upsert_conversation("fake_user", stage="commented")
    with DMLedger(bl_dir, ledger_filename=BLACK_LIQUIDITY_CHANNEL.ledger_filename) as bl_ledger:
        assert bl_ledger.get_conversation(user_handle="fake_user") is None


def test_video_backfill_skips_when_channel_has_no_tutorial_link(tmp_path: Path) -> None:
    empty = _make_fake_channel(tmp_path, with_links=False)
    browser = BlDmBrowser(channel=empty, dry_run=True)
    with DMLedger(empty.state_dir, ledger_filename=empty.ledger_filename) as ledger:
        ledger.upsert_conversation("user_a", broker="exness", stage="intent_matched")
        res = cli.run_video_share_backfill(
            ledger=ledger,
            config={},
            browser=browser,
            private_vars={},
            live=False,
            channel=empty,
        )
    assert len(res["results"]) == 1
    assert res["results"][0]["action"] == "skipped"
    assert res["results"][0]["reason"] == "no_tutorial_link"


def test_export_dm_case_file_uses_channel_account_slug(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _make_fake_channel(tmp_path, with_links=True)
    captured: dict[str, Any] = {}

    from lib.care import case_file

    def fake_write(conn: Any, **kwargs: Any) -> Path:
        captured.update(kwargs)
        return tmp_path / "case.md"

    monkeypatch.setattr(case_file, "write", fake_write)
    path = cli.export_dm_case_file(
        user_handle="customer1",
        display_name="Customer 1",
        round_id="r1",
        reason="needs_human",
        messages=[DmMessage(direction="in", kind="text", text="hi")],
        case_root=tmp_path,
        channel=fake,
    )
    assert path == str(tmp_path / "case.md")
    assert captured["account_slug"] == "fake-dm"


def test_unknown_channel_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(UnknownChannelError):
        resolve_channel("nonexistent_channel")

    rc = cli.main(["report", "--channel", "nonexistent_channel"])
    assert rc == EXIT_ERROR
    err = json.loads(capsys.readouterr().out)
    assert "nonexistent_channel" in err["error"]

    rc2 = cli.main(["defense-test", "--channel", "nonexistent_channel", "hello"])
    assert rc2 == EXIT_ERROR
    err2 = json.loads(capsys.readouterr().out)
    assert "nonexistent_channel" in err2["error"]


def test_channel_settings_rejects_mismatched_cdp_port(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="does not match cdp_port"):
        ChannelSettings(
            slug="bad",
            self_handle="bad",
            cdp_url="http://127.0.0.1:9300",
            cdp_port=9301,
            home_lock_key="home:contabo:9301",
            config_path=tmp_path / "x.yaml",
            state_dir=tmp_path / "s",
        )


def test_build_browser_uses_channel_defaults_when_cli_flags_omitted(tmp_path: Path) -> None:
    fake = _make_fake_channel(tmp_path, with_links=True)
    args = cli.build_parser().parse_args(["probe"])
    browser = cli._build_browser(args, {}, dry_run=True, channel=fake)
    assert browser.cdp_url == "http://127.0.0.1:9299"
    assert browser.home_lock_key == "home:contabo:9299"
    assert browser.self_handle == "fake_acct"
    assert browser.state_dir == fake.state_dir
    assert browser.lock_purpose == "fake_acct_dm:probe"


@pytest.mark.parametrize(
    "peer_text",
    ["ส่งรูปหน้าจอให้ดูได้ไหมครับ", "คุณคือใครครับ", "ชื่ออะไรครับ", "ส่งสลิปให้ดูได้ไหม"],
)
def test_mypasakon_replies_never_name_another_channel(peer_text: str) -> None:
    """31 Dec 2026: the first live @mypasakon DM told a customer we were 'แอดมินช่อง Black Liquidity'."""
    from tools.bl_dm.lunar import plan_lunar_turn

    messages = [{"direction": "in", "text": peer_text, "is_text": True}]
    mpk = plan_lunar_turn(messages, channel_slug="mypasakon").reply_text
    bl = plan_lunar_turn(messages, channel_slug="black_liquidity").reply_text
    assert "ช่อง MYPASAKON" in mpk
    assert "black liquidity" not in mpk.lower()
    assert "@484hmkqs" not in mpk
    assert "ช่อง Black Liquidity" in bl
