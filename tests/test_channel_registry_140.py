"""Offline tests for #140B (Universal 9-System Channel Plug-In) & #140A (MYPASAKON Full-Stack Parity)."""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
import yaml

from lib.care.channels import BLACK_LIQUIDITY_PROFILE, MYPASAKON_PROFILE
from lib.care.outbound_facts import check_outbound_facts, resolve_channel_slug
from lib.channel_registry import (
    IB_SYSTEM_IDS,
    active_channels,
    load_all_channels,
    scan_public_leaks,
    validate_registry,
)
from lib.crm.central_crm import CentralCrmStore
from tools import bl_comment_reply as bcr
from tools import channel_onboard
from tools import lunar_goal_watchdog as wd
from tools import lunar_watch as lw
from tools import rebate_leads_export as rle
from tools.bl_dm import browser as dm_browser
from tools.bl_dm import cli as dm_cli
from tools.bl_dm.channel import (
    BLACK_LIQUIDITY_CHANNEL,
    MYPASAKON_CHANNEL,
    resolve_channel,
)
from tools.bl_dm.intent import load_config as load_dm_config
from tools.bl_dm.intent import match_intent
from tools.bl_dm.ledger import DMLedger
from tools.bl_dm.lunar import plan_lunar_turn
from tools.bl_dm.offense import OFFENSE_OPENER_POOL_BY_INTENT, generate_offense_opener

ROOT = Path(__file__).resolve().parents[1]


# ── #140B: Universal 9-System Channel Plug-In ────────────────────────────────────────────────

def test_registry_loads_and_routes_by_archetype() -> None:
    all_ch = load_all_channels()
    assert {"black_liquidity", "mypasakon", "jadetally"}.issubset(all_ch)

    act = active_channels()
    assert [c.slug for c in act] == ["black_liquidity", "mypasakon"]
    assert len(act) == 2

    for slug in ("black_liquidity", "mypasakon"):
        assert all_ch[slug].archetype == "trader_ib"
        assert all_ch[slug].enabled_system_ids == (1, 2, 3, 4, 5, 6, 7, 8, 9)

    jt = all_ch["jadetally"]
    assert jt.archetype == "entertainment_ip"
    assert jt.active is False
    assert jt.enabled_system_ids == (5, 8, 9)
    assert not (set(jt.enabled_system_ids) & IB_SYSTEM_IDS)


def test_entertainment_ip_with_tiktok_handle_adds_only_system_4(tmp_path: Path) -> None:
    ch_dir = tmp_path / "channels" / "drama_tt"
    ch_dir.mkdir(parents=True)
    (ch_dir / "channel.yaml").write_text(
        "slug: drama_tt\n"
        "archetype: entertainment_ip\n"
        "active: true\n"
        "platforms: [tiktok]\n"
        "self_handle: drama_tt\n"
        "cdp_port: 9295\n"
        "home_lock_key: home:contabo:9295\n",
        encoding="utf-8",
    )
    loaded = load_all_channels(tmp_path / "channels")
    assert loaded["drama_tt"].enabled_system_ids == (4, 5, 8, 9)
    assert not (set(loaded["drama_tt"].enabled_system_ids) & IB_SYSTEM_IDS)


def test_real_repo_registry_is_valid_with_zero_collisions_and_zero_leaks() -> None:
    assert validate_registry() == []
    assert scan_public_leaks() == []


def test_validate_registry_rejects_port_lock_ledger_comment_collisions(tmp_path: Path) -> None:
    ch_root = tmp_path / "config" / "channels"
    for name in ("ch_a", "ch_b"):
        d = ch_root / name
        d.mkdir(parents=True)
        (d / "channel.yaml").write_text(
            f"slug: {name}\n"
            "archetype: trader_ib\n"
            "active: true\n"
            "platforms: [tiktok]\n"
            f"self_handle: {name}\n"
            "cdp_port: 9298\n"
            "home_lock_key: home:contabo:9298\n"
            "dm_state_dir: /tmp/shared-dm\n"
            "dm_ledger_filename: shared.sqlite3\n"
            "comment_state_dir: state/shared-comments\n",
            encoding="utf-8",
        )
    errs = validate_registry(ch_root, repo_root=tmp_path)
    joined = "\n".join(errs)
    assert "cdp_port collision 9298" in joined
    assert "home_lock_key collision" in joined
    assert "dm_ledger_path collision" in joined
    assert "comment_state_dir collision" in joined


def test_public_leak_scanner_fails_closed(tmp_path: Path) -> None:
    cfg = tmp_path / "config"
    ch_dir = cfg / "channels" / "leak_ch"
    ch_dir.mkdir(parents=True)
    bad_url = "https://clicks." + "pip" + "affiliates.com/c?c=1"
    bad_code = "898" + "DY"
    (ch_dir / "channel.yaml").write_text(
        f"slug: leak_ch\narchetype: trader_ib\nactive: false\nnote: {bad_url}\n",
        encoding="utf-8",
    )
    (cfg / "leak-dm.yaml").write_text(f"code: {bad_code}\n", encoding="utf-8")
    (cfg / "leak-comment-inbox-replies.md").write_text(
        "url: https://one." + "exness" + "onelink.com/a/1\n",
        encoding="utf-8",
    )
    findings = scan_public_leaks(tmp_path)
    files = {f["file"] for f in findings}
    assert "config/channels/leak_ch/channel.yaml" in files
    assert "config/leak-dm.yaml" in files
    assert "config/leak-comment-inbox-replies.md" in files


def test_channel_onboard_cli_commands(capsys: pytest.CaptureFixture[str]) -> None:
    assert channel_onboard.main(["list", "--active-only", "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed["count"] == 2
    assert [c["slug"] for c in listed["channels"]] == ["black_liquidity", "mypasakon"]

    assert channel_onboard.main(["validate", "--json"]) == 0
    val = json.loads(capsys.readouterr().out)
    assert val == {"ok": True, "errors": []}

    assert channel_onboard.main(["systems", "--channel", "jadetally", "--json"]) == 0
    jt_sys = json.loads(capsys.readouterr().out)
    assert jt_sys["enabled_system_ids"] == [5, 8, 9]


# ── #140A: MYPASAKON Full-Stack Parity & Zero Cross-Channel Bleed ────────────────────────────

def test_tiktok_story_verified_prefix_present() -> None:
    data = yaml.safe_load((ROOT / "config" / "tiktok-story.yaml").read_text(encoding="utf-8"))
    assert "https://terminal.mooniex.com/tiktok-media" in (data.get("verified_url_prefixes") or [])


def test_mypasakon_dm_channel_isolation_and_keywords() -> None:
    mpk = resolve_channel("mypasakon")
    assert mpk is MYPASAKON_CHANNEL
    assert mpk.slug == "mypasakon"
    assert mpk.self_handle == "mypasakon"
    assert mpk.cdp_port == 9292
    assert mpk.cdp_url == "http://127.0.0.1:9292"
    assert mpk.home_lock_key == "home:contabo:9292"
    assert mpk.state_dir == Path("/opt/MoonieXHQ/Work/mpk-dm/state")
    assert mpk.ledger_filename == "mpk_dm.sqlite3"
    assert mpk.account_slug == "mpk-dm"
    assert mpk.lock_purpose_prefix == "mypasakon_dm"
    assert mpk.tutorial_links == {}

    # Zero overlap with BLACK LIQUIDITY
    assert mpk.cdp_port != BLACK_LIQUIDITY_CHANNEL.cdp_port
    assert mpk.home_lock_key != BLACK_LIQUIDITY_CHANNEL.home_lock_key
    assert mpk.state_dir != BLACK_LIQUIDITY_CHANNEL.state_dir
    assert mpk.ledger_path != BLACK_LIQUIDITY_CHANNEL.ledger_path
    assert mpk.config_path != BLACK_LIQUIDITY_CHANNEL.config_path

    # Never inherits BL tutorial videos
    assert dm_cli._select_tutorial_video_url("exness", "stage3_exness", ["exness"], channel=mpk) == ("", "")
    assert dm_cli._select_tutorial_video_url("xm", "stage3_xm", ["xm"], channel=mpk) == ("", "")

    cfg = load_dm_config(mpk.config_path)
    assert cfg["browser"]["cdp_url"] == "http://127.0.0.1:9292"
    assert cfg["browser"]["home_lock_key"] == "home:contabo:9292"
    for kw in ("mypasakoncta", "อินดิเคเตอร์", "อีบุ๊ก", "คอร์สฟรี"):
        hit = match_intent(kw, cfg)
        assert hit.matched and hit.intent == "value_magnet", f"expected value_magnet for {kw}, got {hit}"
    sg1_hit = match_intent("ชีททอง1", cfg)
    assert sg1_hit.matched and sg1_hit.intent == "sheet_gold_1", f"expected sheet_gold_1, got {sg1_hit}"


def test_mypasakon_lunar_and_offense_have_zero_bl_bleed() -> None:
    bl_xm = BLACK_LIQUIDITY_PROFILE.partner_config["xm_code"]
    bl_exness_pid = BLACK_LIQUIDITY_PROFILE.partner_config["exness_partner_id"]
    mpk_vars = {
        "xm_rebate_code": "SYNTHXM1",
        "exness_partner_id": "999988887777",
        "line_oa_id": "@mooniex",
    }

    dec_xm = plan_lunar_turn(
        [{"direction": "in", "text": "มีบัญชี XM อยู่แล้วครับ ไม่เคยรับรีเบตมาก่อนครับ"}],
        private_vars=mpk_vars,
        channel_slug="mypasakon",
        facts_mode="log_only",
    )
    assert dec_xm.stage == "stage3b_xm_existing_additional_account"
    assert "SYNTHXM1" in dec_xm.reply_text
    assert bl_xm not in dec_xm.reply_text
    assert "@484hmkqs" not in dec_xm.reply_text
    assert "black_liquidity" not in dec_xm.reply_text.lower()

    dec_ex_new = plan_lunar_turn(
        [{"direction": "in", "text": "ยังไม่มีบัญชี Exness ครับ ไม่เคยรับรีเบตมาก่อนครับ"}],
        private_vars=mpk_vars,
        channel_slug="mypasakon",
        facts_mode="log_only",
    )
    assert dec_ex_new.stage == "stage3c_exness_new_registration"
    assert "@mypasakon" in dec_ex_new.reply_text
    assert "@black_liquidity" not in dec_ex_new.reply_text

    dec_link = plan_lunar_turn(
        [{"direction": "in", "text": "ขอลิงก์หน่อยครับ"}],
        private_vars=mpk_vars,
        channel_slug="mypasakon",
        facts_mode="log_only",
    )
    assert "@mooniex" in dec_link.reply_text
    assert "@484hmkqs" not in dec_link.reply_text
    assert bl_exness_pid not in dec_link.reply_text

    # Offense opener never mentions Black Liquidity when channel_slug='mypasakon'
    for intent in OFFENSE_OPENER_POOL_BY_INTENT:
        opener, _src = generate_offense_opener(intent=intent, use_llm=False, channel_slug="mypasakon")
        assert "black liquidity" not in opener.lower()


def test_bl_comment_reply_mypasakon_preset_and_inbox_blocks() -> None:
    preset = bcr.resolve_comment_channel("mypasakon")
    assert preset["account"] == "mypasakon"
    assert preset["cdp_url"] == "http://127.0.0.1:9292"
    assert preset["lock_key"] == "home:contabo:9292"
    assert preset["state_dir"] == ROOT / "state" / "mpk-comment-reply"
    assert preset["bl_dm_state_dir"] == Path("/opt/MoonieXHQ/Work/mpk-dm/state")
    assert preset["parked_tab_url"] == "about:blank#mpk-comments"
    assert "mypasakon" in preset["our_handles"]

    inbox_md = preset["inbox_path"].read_text(encoding="utf-8")
    assert "%" not in inbox_md
    assert "$" not in inbox_md
    assert "http://" not in inbox_md and "https://" not in inbox_md
    blocks = bcr.parse_inbox_blocks(inbox_md)
    headings = " ".join(b["heading"] for b in blocks)
    for kw in ("คืนสเปรด", "รีเบต", "XM", "EXNESS", "mypasakoncta", "ชีททอง1", "อินดิเคเตอร์", "อีบุ๊ก", "คอร์สฟรี"):
        assert kw in headings

    reg = bcr.apply_channel_extra_keywords(bcr.Registry(), preset)
    for kw in ("mypasakoncta", "ชีททอง1", "อินดิเคเตอร์", "อีบุ๊ก", "คอร์สฟรี"):
        hit = bcr.match_keywords(f"ขอ {kw} ครับ", reg.intents)
        assert hit is not None and hit[0].live is True

    with pytest.raises(ValueError, match="Unknown channel"):
        bcr.resolve_comment_channel("unknown_channel_xyz")


def test_lunar_watch_and_goal_watchdog_mypasakon_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
    old_iso = (now - timedelta(minutes=90)).isoformat(timespec="seconds").replace("+00:00", "Z")
    mpk_dm = tmp_path / "mpk_dm.sqlite3"
    con = sqlite3.connect(mpk_dm)
    con.execute(
        "CREATE TABLE conversations (id INTEGER PRIMARY KEY, user_handle, stage, needs_human, "
        "last_user_msg_at, last_out_at, last_handled_preview)"
    )
    con.execute("CREATE TABLE messages (conversation_id, ts, text)")
    con.execute("INSERT INTO conversations VALUES (1, 'mpk_peer', 'replied', 0, ?, NULL, NULL)", (old_iso,))
    con.commit()
    con.close()

    probs = lw.check_dm(mpk_dm, now, feature="tiktok_dm_mypasakon")
    assert len(probs) == 1
    assert probs[0][0].startswith("dm:tiktok_dm_mypasakon:")
    assert probs[0][1] == "tiktok_dm_mypasakon"

    # Goal watchdog channel filter
    crm = CentralCrmStore(sqlite_path=tmp_path / "crm.sqlite3")
    past = (now - timedelta(hours=2)).isoformat(timespec="seconds").replace("+00:00", "Z")
    for ch_slug, handle in (("black_liquidity", "bl_p1"), ("mypasakon", "mpk_p1")):
        crm.upsert_turn({
            "ts": past,
            "platform": "tiktok_dm",
            "channel_slug": ch_slug,
            "platform_user_id": handle,
            "display_name": handle,
            "waiting_for": "broker",
            "next_action_type": "dm_followup",
            "next_action_at": past,
        })
    seen: list[str] = []
    res = wd.run_goal_watchdog(
        crm,
        now_iso=now.isoformat(timespec="seconds").replace("+00:00", "Z"),
        live_send=True,
        channel="mypasakon",
        deliver_fn=lambda **kw: seen.append(f"{kw['channel_slug']}:{kw['platform_user_id']}") or {"ok": True},
    )
    assert res["due_inspected"] == 1
    assert seen == ["mypasakon:mpk_p1"]

    # _deliver_tiktok_dm uses MYPASAKON_CHANNEL + mpk_dm.sqlite3
    seen_browser: dict[str, Any] = {}

    class _FakeDmBrowser:
        send_clicked = False

        def __init__(self, **kw: Any) -> None:
            seen_browser.update(kw)

        def __enter__(self) -> "_FakeDmBrowser":
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def _ensure_page(self) -> None:
            return None

        def send_dm(self, *_a: Any, **_kw: Any) -> dict[str, Any]:
            return {"status": "sent", "sent_parts": 1}

    monkeypatch.setattr(dm_browser, "BlDmBrowser", _FakeDmBrowser)
    mpk_state = tmp_path / "mpk-state"
    with DMLedger(mpk_state, ledger_filename=MYPASAKON_CHANNEL.ledger_filename) as led:
        conv = led.upsert_conversation("mpk_live_user", stage="replied")
        led.record_message(
            conversation_id=conv["id"],
            user_handle="mpk_live_user",
            direction="in",
            mode="defense",
            text="hi",
            status="received",
            ts=(datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(timespec="seconds").replace("+00:00", "Z"),
        )
    out = wd._deliver_tiktok_dm(handle="mpk_live_user", channel_slug="mypasakon", text="ok", state_dir=mpk_state)
    assert out["ok"] is True
    assert seen_browser["channel"] is MYPASAKON_CHANNEL


def test_rebate_leads_export_mypasakon_and_all(tmp_path: Path) -> None:
    def _mk_comments(p: Path, acct: str, body: str) -> None:
        con = sqlite3.connect(p)
        con.execute(
            "CREATE TABLE actions (id INTEGER PRIMARY KEY, account TEXT, subject TEXT, kind TEXT, status TEXT, "
            "reason TEXT, author TEXT, context TEXT, text TEXT, text_norm TEXT, created_at TEXT, updated_at TEXT)"
        )
        con.execute(
            "INSERT INTO actions VALUES (1, ?, 's1', 'reply', 'sent', '', 'priv_user', '', ?, ?, "
            "'2026-12-28T20:00:00Z', '2026-12-28T20:00:00Z')",
            (acct, body, body.lower()),
        )
        con.commit()
        con.close()

    def _mk_dm(p: Path, body: str) -> None:
        con = sqlite3.connect(p)
        con.execute(
            "CREATE TABLE conversations (id INTEGER PRIMARY KEY, user_handle TEXT, source_comment_id TEXT, "
            "intent TEXT, broker TEXT, stage TEXT, needs_human INTEGER, last_user_msg_at TEXT, created_at TEXT, updated_at TEXT)"
        )
        con.execute(
            "CREATE TABLE messages (id INTEGER PRIMARY KEY, conversation_id INTEGER, direction TEXT, mode TEXT, "
            "first_message INTEGER, intent TEXT, text TEXT, ts TEXT, status TEXT)"
        )
        con.execute(
            "INSERT INTO conversations VALUES (1, 'priv_dm', '1', 'value_magnet', 'xm', 'replied', 0, "
            "'2026-12-28T21:00:00Z', '2026-12-28T21:00:00Z', '2026-12-28T21:00:00Z')"
        )
        con.execute(
            "INSERT INTO messages VALUES (1, 1, 'in', 'defense', 1, 'value_magnet', ?, '2026-12-28T21:00:00Z', 'received')",
            (body,),
        )
        con.commit()
        con.close()

    bl_c = tmp_path / "bl_c.sqlite3"
    bl_d = tmp_path / "bl_d.sqlite3"
    mpk_c = tmp_path / "mpk_c.sqlite3"
    mpk_d = tmp_path / "mpk_d.sqlite3"
    _mk_comments(bl_c, "black_liquidity", "สนใจ รีเบต xm")
    _mk_dm(bl_d, "คืนสเปรด xm")
    _mk_comments(mpk_c, "mypasakon", "ขอ ชีททอง1")
    _mk_dm(mpk_d, "mypasakoncta exness")

    payload = rle.build_rebate_leads(
        date_str="2026-12-29",
        comments_db=bl_c,
        dm_db=bl_d,
        care_db=tmp_path / "missing_care.db",
        line_counts_json=tmp_path / "missing_lc.json",
        channel="all",
        mpk_comments_db=mpk_c,
        mpk_dm_db=mpk_d,
    )
    assert payload["sources"]["mypasakon_dm"]["status"] == "ok"
    assert set(payload["by_channel"]) == {"black_liquidity", "mypasakon"}
    mpk_clip = next(c for c in payload["by_channel_clip"] if c["channel"] == "mypasakon")
    assert mpk_clip["h24"]["comment_matches"] == 1
    assert mpk_clip["h24"]["dm_inquiries"] == 1
    assert "priv_user" not in json.dumps(payload)
    assert "priv_dm" not in json.dumps(payload)


def test_outbound_facts_cross_channel_firewall_mypasakon_vs_bl() -> None:
    assert resolve_channel_slug("mpk_dm") == "mypasakon"
    assert resolve_channel_slug("mpk_tiktok_dm") == "mypasakon"

    mpk_code = MYPASAKON_PROFILE.partner_config["xm_code"]
    bl_code = BLACK_LIQUIDITY_PROFILE.partner_config["xm_code"]
    assert mpk_code and bl_code and mpk_code != bl_code

    assert check_outbound_facts("mypasakon", [mpk_code])["ok"] is True
    assert check_outbound_facts("mypasakon", [bl_code])["ok"] is False
    assert check_outbound_facts("black_liquidity", [mpk_code])["ok"] is False


def test_mpk_systemd_units_staggered_and_isolated() -> None:
    dm_svc = (ROOT / "deploy/systemd/org-mpk-dm.service").read_text(encoding="utf-8")
    dm_tmr = (ROOT / "deploy/systemd/org-mpk-dm.timer").read_text(encoding="utf-8")
    cm_svc = (ROOT / "deploy/systemd/org-mpk-comment-delta.service").read_text(encoding="utf-8")
    cm_tmr = (ROOT / "deploy/systemd/org-mpk-comment-delta.timer").read_text(encoding="utf-8")

    assert "--channel mypasakon" in dm_svc
    assert "/opt/MoonieXHQ/Work/mpk-dm/state" in dm_svc
    assert "state/mpk-comment-reply/ledger.sqlite3" in dm_svc
    assert "*:05,35:00 Asia/Bangkok" in dm_tmr

    assert "--channel mypasakon" in cm_svc
    assert "--bl-dm-state-dir /opt/MoonieXHQ/Work/mpk-dm/state" in cm_svc
    assert "--state-dir /opt/MoonieXHQ/Agents/Core/state/mpk-comment-reply" in cm_svc
    assert "*:20,50:00 Asia/Bangkok" in cm_tmr
