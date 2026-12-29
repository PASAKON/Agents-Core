"""Offline pytest suite for LuNar v2 plug-and-play engine (#141)."""
from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.lunar_v2 import (  # noqa: E402
    BrandFirewallFilter,
    CanonicalTurn,
    DebounceBuffer,
    IntentRouter,
    LunarV2Kernel,
    PlaybookSpec,
    PlugSpec,
    RouteRule,
    ToolPackGuard,
    apply_platform_policy,
    load_playbooks,
    load_plugs,
    validate_plug_and_playbooks,
)
from tools import lunar_v2 as cli  # noqa: E402


def test_all_playbooks_and_plugs_validate_cleanly_and_detect_collisions():
    playbooks = load_playbooks()
    plugs = load_plugs()
    assert set(playbooks.keys()) == {
        "lunar_ib_closing_v1",
        "value_magnet_academy_v1",
        "care_backpay_support_v1",
        "entertainment_community_v1",
        "b2b_sponsor_concierge_v1",
    }
    assert set(plugs.keys()) == {
        "bl_tiktok",
        "bl_line_oa",
        "mypasakon_tiktok",
        "mooniex_line_oa",
        "jadetally_community",
    }
    assert validate_plug_and_playbooks(plugs, playbooks) == []
    assert playbooks["entertainment_community_v1"].tool_pack == ()

    # Duplicate active cdp_port / home_lock_key / ledger_path MUST be rejected
    dup_plugs = dict(plugs)
    dup_plugs["dup_test"] = PlugSpec(
        plug_id="dup_test",
        channel_slug="test",
        platform="tiktok_dm",
        active=True,
        routes=(RouteRule(id="d", playbook="lunar_ib_closing_v1", default=True),),
        cdp_port=9282,
        home_lock_key="home:contabo:9282",
        state_dir="/opt/MoonieXHQ/Work/bl-dm/state",
        ledger_db="bl_dm.sqlite3",
    )
    errs = validate_plug_and_playbooks(dup_plugs, playbooks)
    assert any("duplicate active cdp_port 9282" in e for e in errs)
    assert any("duplicate active home_lock_key" in e for e in errs)
    assert any("duplicate active ledger_path" in e for e in errs)

    # Non-empty tool_pack on entertainment_community_v1 MUST be rejected
    bad_pb = dict(playbooks)
    bad_pb["entertainment_community_v1"] = PlaybookSpec(
        id="entertainment_community_v1",
        version="1.0",
        description="bad",
        pattern="non_ib_community",
        tool_pack=("partner_lookup_ro",),
    )
    assert any("must have empty tool_pack" in e for e in validate_plug_and_playbooks(plugs, bad_pb))


def test_shared_playbook_isolated_params_and_handle_firewall():
    playbooks = load_playbooks()
    plugs = load_plugs()
    kernel = LunarV2Kernel(plugs, playbooks)

    bl_turn = CanonicalTurn(plug_id="bl_tiktok", platform="tiktok_dm", thread_id="t1", text="เทรด XM อยู่ครับ")
    mpk_turn = CanonicalTurn(plug_id="mypasakon_tiktok", platform="tiktok_dm", thread_id="t2", text="เทรด XM อยู่ครับ")

    bl_out = kernel.handle_turn(
        "bl_tiktok",
        bl_turn,
        private_vars={"xm_code": "TESTBL", "line_oa_id": "@484hmkqs"},
        banned_codes=("TESTMPK",),
        use_outbound_facts=False,
    )
    mpk_out = kernel.handle_turn(
        "mypasakon_tiktok",
        mpk_turn,
        private_vars={"xm_code": "TESTMPK", "line_oa_id": "@mooniex"},
        banned_codes=("TESTBL",),
        use_outbound_facts=False,
    )

    assert bl_out.action == "reply" and bl_out.playbook_id == "lunar_ib_closing_v1"
    assert mpk_out.action == "reply" and mpk_out.playbook_id == "lunar_ib_closing_v1"
    assert "TESTBL" in bl_out.bubbles and "@484hmkqs" in bl_out.bubbles
    assert "TESTMPK" not in " ".join(bl_out.bubbles) and "@mooniex" not in " ".join(bl_out.bubbles)
    assert "TESTMPK" in mpk_out.bubbles and "@mooniex" in mpk_out.bubbles
    assert "TESTBL" not in " ".join(mpk_out.bubbles) and "@484hmkqs" not in " ".join(mpk_out.bubbles)

    # Firewall blocks cross-channel handles and outbound_facts violations in enforce mode
    fw = BrandFirewallFilter()
    assert not fw.check(plugs["bl_tiktok"], playbooks["lunar_ib_closing_v1"], ["ทัก @mooniex ได้เลย"], use_outbound_facts=False).ok
    assert not fw.check(plugs["mypasakon_tiktok"], playbooks["lunar_ib_closing_v1"], ["ทัก @484hmkqs ได้เลย"], use_outbound_facts=False).ok
    assert not fw.check(
        plugs["bl_tiktok"],
        playbooks["lunar_ib_closing_v1"],
        ["กด https://unverified-broker.invalid/signup"],
        customer_text="ขอสมัคร",
        use_outbound_facts=True,
    ).ok


def test_multi_playbook_switching_on_mypasakon_and_mooniex():
    playbooks = load_playbooks()
    plugs = load_plugs()
    kernel = LunarV2Kernel(plugs, playbooks)
    router = IntentRouter(playbooks)

    # mypasakon_tiktok: 3 distinct routes + safety preemption over sticky active playbook
    assert router.route(plugs["mypasakon_tiktok"], "สนใจรีเบต")[1] == "lunar_ib_closing_v1"
    assert router.route(plugs["mypasakon_tiktok"], "mypasakoncta")[1] == "value_magnet_academy_v1"
    assert router.route(plugs["mypasakon_tiktok"], "ขอชีททอง1หน่อยครับ")[1] == "value_magnet_academy_v1"

    preempt = kernel.handle_turn(
        "mypasakon_tiktok",
        CanonicalTurn(
            plug_id="mypasakon_tiktok",
            platform="tiktok_dm",
            thread_id="t9",
            text="ถอนเงินไม่เข้าเลยครับ",
            active_playbook="value_magnet_academy_v1",
        ),
        use_outbound_facts=False,
    )
    assert preempt.playbook_id == "care_backpay_support_v1"
    assert preempt.action == "needs_human"
    assert preempt.escalate_lane == "cos"

    # mooniex_line_oa: all 4 playbooks switch cleanly
    assert router.route(plugs["mooniex_line_oa"], "ถอนเงินไม่เข้า")[1] == "care_backpay_support_v1"
    assert router.route(plugs["mooniex_line_oa"], "อยากได้อีบุ๊กฟรี")[1] == "value_magnet_academy_v1"
    assert router.route(plugs["mooniex_line_oa"], "สนใจสมัครรีเบต XM")[1] == "lunar_ib_closing_v1"
    assert router.route(plugs["mooniex_line_oa"], "ติดต่อเป็นสปอนเซอร์ครับ")[1] == "b2b_sponsor_concierge_v1"


def test_entertainment_community_has_zero_ib_tools():
    playbooks = load_playbooks()
    plugs = load_plugs()
    kernel = LunarV2Kernel(plugs, playbooks)

    out = kernel.handle_turn(
        "jadetally_community",
        CanonicalTurn(plug_id="jadetally_community", platform="youtube_comments", thread_id="yt1", text="ตอนต่อไปมาเมื่อไหร่ครับ"),
        use_outbound_facts=False,
    )
    assert out.playbook_id == "entertainment_community_v1"
    assert out.action == "reply"
    assert out.tool_calls == ()

    guard = ToolPackGuard(playbooks["entertainment_community_v1"])
    with pytest.raises(PermissionError, match="not allowed to invoke tool"):
        guard.invoke("partner_lookup_ro", mt5_id="12345678")


def test_platform_adapter_edge_rules():
    # tiktok_dm strips raw URLs and emits standalone line_oa_buffer bubble
    dm = apply_platform_policy(
        "tiktok_dm",
        ["สมัครได้ที่ https://example.com/signup หรือ bit.ly/abc 😊"],
        line_oa_buffer="@mooniex",
    )
    assert dm.url_stripped is True
    assert "example.com" not in " ".join(dm.formatted_bubbles)
    assert "😊" not in " ".join(dm.formatted_bubbles)
    assert dm.formatted_bubbles[-1] == "@mooniex"

    # tiktok_comments strips URLs, %, $, code/โค้ด and enforces <=140 chars
    cm = apply_platform_policy(
        "tiktok_comments",
        ["ใช้ code โค้ด รับ 30% $50 ที่ https://example.com " + ("ก" * 160)],
    )
    joined_cm = " ".join(cm.formatted_bubbles)
    assert "example.com" not in joined_cm
    assert "%" not in joined_cm and "$" not in joined_cm
    assert "code" not in joined_cm.lower() and "โค้ด" not in joined_cm
    assert len(cm.formatted_bubbles[0]) <= 140

    # line_oa picks free reply API <55s, else chat.line.biz fallback
    oa_free = apply_platform_policy("line_oa", ["ok"], reply_token="tok-1", reply_token_age_s=10.0)
    oa_stale = apply_platform_policy("line_oa", ["ok"], reply_token="tok-1", reply_token_age_s=120.0)
    oa_none = apply_platform_policy("line_oa", ["ok"], reply_token=None, reply_token_age_s=None)
    assert oa_free.transport == "line_reply_api_free"
    assert oa_stale.transport == "chat_line_biz_fallback"
    assert oa_none.transport == "chat_line_biz_fallback"

    # line_openchat strips https:// scheme and prepends @mention
    oc = apply_platform_policy("line_openchat", ["ดูที่ https://mooniex.com/vip"], user_handle="somchai")
    assert oc.formatted_bubbles[0].startswith("@somchai ")
    assert "https://" not in oc.formatted_bubbles[0]
    assert "mooniex.com/vip" in oc.formatted_bubbles[0]


def test_debounce_buffer_coalesces_rapid_burst_with_single_holding_ack():
    buf = DebounceBuffer(settle_s=75.0, max_settle_s=90.0)
    ack1 = buf.ingest_event(CanonicalTurn(plug_id="mypasakon_tiktok", platform="tiktok_dm", thread_id="u1", text="สวัสดีครับ", timestamp_s=100.0))
    ack2 = buf.ingest_event(CanonicalTurn(plug_id="mypasakon_tiktok", platform="tiktok_dm", thread_id="u1", text="ขอชีททอง1", timestamp_s=105.0))
    ack3 = buf.ingest_event(CanonicalTurn(plug_id="mypasakon_tiktok", platform="tiktok_dm", thread_id="u1", text="มีพอร์ตแล้ว", has_media=True, timestamp_s=112.0))

    assert ack1 is None
    assert ack2 is not None
    assert ack3 is None  # at most 1 holding ack per burst
    assert buf.flush_ready(150.0) == []  # only 38s quiet
    flushed = buf.flush_ready(187.0)  # 75s quiet after last message
    assert len(flushed) == 1
    assert flushed[0].message_count == 3
    assert flushed[0].has_media is True
    assert flushed[0].text == "สวัสดีครับ\nขอชีททอง1\nมีพอร์ตแล้ว"


def test_cli_validate_list_route_simulate(capsys):
    assert cli.main(["validate", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True

    assert cli.main(["list-plugs", "--json"]) == 0
    assert len(json.loads(capsys.readouterr().out)["plugs"]) == 5

    assert cli.main(["route", "--plug", "mypasakon_tiktok", "--text", "mypasakoncta", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["playbook_id"] == "value_magnet_academy_v1"

    assert cli.main(["simulate", "--plug", "mooniex_line_oa", "--text", "รีเบต XM เข้ากี่โมง", "--reply-token-age-s", "10", "--json"]) == 0
    sim = json.loads(capsys.readouterr().out)
    assert sim["playbook_id"] == "care_backpay_support_v1"
    assert sim["transport"] == "line_reply_api_free"
    assert sim["action"] == "reply"
