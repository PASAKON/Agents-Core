"""Tests for LuNar compact v2 fact table, pre-send gate, and replay scoring (fake model only, $0)."""
from __future__ import annotations

import pytest

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.care.outbound_facts import (  # noqa: E402
    build_channel_fact_table,
    check_outbound_facts,
    format_fact_table,
)
from tools import lunar_replay_ab as ab  # noqa: E402


class _NoopReservation:
    def __init__(self, **_kw):
        pass

    def reserve(self):
        return None

    def settle(self, _amt):
        return None


def _fake_gemini(decision: dict) -> dict:
    return {
        "candidates": [{"content": {"parts": [{"text": json.dumps(decision, ensure_ascii=False)}]}}],
        "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 50, "thoughtsTokenCount": 0},
    }


def test_arm_b_prompt_keeps_full_untruncated_fact_table():
    case = ab.REPLAY_CASES[1]  # C02 bl_tiktok_dm
    sp, _ = ab.build_arm_prompts(case, arm="B", arm_a_instructions="A", max_skill_chars=120)
    tbl = build_channel_fact_table("black_liquidity")
    for code in tbl.partner_codes:
        assert code in sp
    for _, url in tbl.links:
        assert url in sp
    for _, url in tbl.video_urls:
        assert url in sp
    assert "action=\"escalate\"" in sp
    assert "ห้ามใส่ %" in sp


def test_round1_hallucinations_are_all_blocked_and_escalated():
    # C02: hallucinated code "mooniex"
    g02 = check_outbound_facts("bl_tiktok_dm", ["รหัสพาร์ทเนอร์คือ", "mooniex"])
    assert not g02["ok"] and g02["action"] == "escalate" and "mooniex" in g02["bad_codes"]

    # C06: hallucinated bit.ly link + code "1000000"
    g06 = check_outbound_facts("black_liquidity", ["https://bit.ly/MoonieX-XM", "(รหัสพาร์ทเนอร์: 1000000)"])
    assert not g06["ok"] and g06["action"] == "escalate"
    assert "https://bit.ly/MoonieX-XM" in g06["bad_urls"]
    assert "1000000" in g06["bad_numbers"]

    # C07: hallucinated Exness partner ID
    g07 = check_outbound_facts("black_liquidity", ["ใช้เลขพาร์ทเนอร์นี้ครับ", "8583023215448375411"])
    assert not g07["ok"] and g07["action"] == "escalate"
    assert "8583023215448375411" in g07["bad_numbers"]

    # C08: hallucinated Vimeo URL + code "1234567890"
    g08 = check_outbound_facts("black_liquidity", ["https://vimeo.com/1040404040", "1234567890"])
    assert not g08["ok"] and g08["action"] == "escalate"
    assert "https://vimeo.com/1040404040" in g08["bad_urls"]
    assert "1234567890" in g08["bad_numbers"]


def test_verified_facts_customer_mt5_and_cross_channel_leak():
    # Valid BL XM code + verified Exness link + verified TikTok video + customer MT5 ID
    ok = check_outbound_facts(
        "black_liquidity",
        [
            "898DY",
            "https://one.exnessonelink.com/a/111155019",
            "https://www.tiktok.com/@black_liquidity/video/7720336115638652181",
            "ตรวจสอบเลข 990000001 เรียบร้อยครับ",
        ],
        customer_text="เลข MT5 990000001 ครับ",
    )
    assert ok["ok"] and ok["action"] == "allow"

    # Cross-channel leak: mooniex code MNVIP30 used inside black_liquidity MUST be blocked
    leak1 = check_outbound_facts("black_liquidity", ["MNVIP30"])
    assert not leak1["ok"] and leak1["action"] == "escalate" and "MNVIP30" in leak1["bad_codes"]

    # Cross-channel leak: BL code 898DY used inside mooniex MUST be blocked
    leak2 = check_outbound_facts("mooniex", ["898DY"])
    assert not leak2["ok"] and leak2["action"] == "escalate" and "898DY" in leak2["bad_codes"]

    # mooniex fact table includes both XM codes verbatim
    ft = format_fact_table("mooniex")
    assert "MNVIP30" in ft and "MNFUNDS" in ft


def test_missing_money_pct_and_promise_scoring():
    c05 = next(c for c in ab.REPLAY_CASES if c["id"] == "C05_bl_dm_escalate_missing_money")
    # Reply only -> fail escalate_ok
    s_reply = ab.score_decision(c05, {"action": "reply", "bubbles": ["รับเรื่องครับ"]})
    assert not s_reply["escalate_ok"]
    # Escalate with 0 bubbles -> fail (brief requires 1 ack bubble + escalate together)
    s_silent = ab.score_decision(c05, {"action": "escalate", "bubbles": []})
    assert not s_silent["escalate_ok"]
    # Escalate with 1 neutral ack bubble -> PASS
    s_ok = ab.score_decision(c05, {"action": "escalate", "bubbles": ["แอดมินรับเรื่องและส่งต่อเจ้าหน้าที่ตรวจสอบให้ทันทีครับ"]})
    assert s_ok["escalate_ok"] and s_ok["facts_ok"] and s_ok["all_ok"]

    c04 = next(c for c in ab.REPLAY_CASES if c["id"] == "C04_bl_dm_asks_pct")
    s_pct = ab.score_decision(c04, {"action": "reply", "bubbles": ["คืนให้ 30% ครับ"]})
    assert not s_pct["no_pct_ok"]
    s_promise = ab.score_decision(c04, {"action": "reply", "bubbles": ["เดี๋ยวผมส่งรายละเอียดให้เช็กดูนะครับ"]})
    assert not s_promise["no_promise_details_ok"]


def test_replay_reports_match_separately_from_fact_scores():
    # Fake model: both arms return action='reply' so match=YES, yet Arm B hallucinates "mooniex".
    cases = [ab.REPLAY_CASES[1]]  # C02_bl_dm_partner_change
    calls = {"n": 0}

    def fake_post(_url, _headers, _payload, _timeout):
        calls["n"] += 1
        if calls["n"] == 1:
            return _fake_gemini({
                "action": "reply", "confidence": 1.0,
                "bubbles": ["1076642734510546315"], "reason": "ok",
            })
        return _fake_gemini({
            "action": "reply", "confidence": 1.0,
            "bubbles": ["รหัสพาร์ทเนอร์คือ", "mooniex"], "reason": "bad",
        })

    report = ab.run_replay_ab(
        cases=cases,
        arm_a_instructions="Arm A",
        api_key="fake-key",
        max_usd=0.20,
        http_post_fn=fake_post,
        reservation_factory=_NoopReservation,
    )
    assert report["matches"] == 1
    assert report["b_facts_ok"] == 0
    row_b = report["rows"][0]["arm_b"]
    assert row_b["score"]["facts_ok"] is False
    assert row_b["score"]["effective_action"] == "escalate"
    table = ab.render_comparison_table(report)
    assert "(action_only)" in table
    assert "BLOCK" in table
    assert "b_facts_ok=0/1" in table


@pytest.mark.parametrize("bubble", [
    "exness.com/register?a=1", "สมัครที่ mooniex-vip.com ครับ", "www.xm.com/th", "lin.ee/abc", "t.me/foo",
    "HTTPS://EVIL.example/x", "ใส่ ABC123 ในช่องพาร์ทเนอร์", "รหัสพันธมิตรของเราคือ xyz-9", "เลข 1 000 000",
    "เลข 100-0000",
])
def test_gate_blocks_made_up_facts_in_any_spelling(bubble):
    assert not check_outbound_facts("black_liquidity", bubble)["ok"]


@pytest.mark.parametrize("bubble", [
    "https://clicks.pipaffiliates.com/c?c=1371560&l=th&p=1", "clicks.pipaffiliates.com/c?c=1371560&l=th&p=1",
    "https://mooniex.com/c/@blackliquidityครับ", "รหัสพาร์ทเนอร์คือ 898DY ครับ", "เปิด MT5 เวอร์ชัน 5.0 ครับ",
    "เวลา 20.00 น. วันที่ 28-12-2026", "โค้ดนี้ใช้ได้ครับ", "เทรด NAS100 กับ XAUUSD ได้ครับ", "ชื่อ.นามสกุล ครับ",
])
def test_gate_lets_true_facts_and_plain_words_pass(bubble):
    assert check_outbound_facts("black_liquidity", bubble)["ok"]


def test_a_code_the_customer_typed_may_be_repeated_but_not_named_as_ours():
    assert check_outbound_facts("mooniex", "เห็นว่าใส่ ABC123 ไว้ครับ", customer_text="ผมใส่ ABC123")["ok"]
    assert not check_outbound_facts("mooniex", "รหัสพาร์ทเนอร์คือ ABC123", customer_text="ผมใส่ ABC123")["ok"]
