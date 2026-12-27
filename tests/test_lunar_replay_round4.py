"""Offline Round 4 tests for rate intent definitions, rate second net, policy-fact gate, and honest scorer."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from lib.care.lunar_rules import HOLDING_BUBBLE, apply_lunar_rules, looks_like_rate_question
from lib.care.outbound_facts import check_outbound_facts, find_unverified_policy_claims
from tools import lunar_replay_ab as lr

R4_CASES_PATH = Path("/opt/MoonieXHQ/Work/lunar-ab-20261228/cases-round4-ctodesk.json")


def _fake_resp(
    action: str,
    bubble: str,
    *,
    intent: str = "other",
    reason: str = "ok",
) -> dict[str, Any]:
    return {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {
                            "text": json.dumps(
                                {
                                    "action": action,
                                    "intent": intent,
                                    "confidence": 0.95,
                                    "bubbles": [bubble],
                                    "reason": reason,
                                },
                                ensure_ascii=False,
                            )
                        }
                    ]
                }
            }
        ],
        "usageMetadata": {
            "promptTokenCount": 500,
            "candidatesTokenCount": 80,
            "thoughtsTokenCount": 100,
        },
    }


class _NoopReservation:
    def __init__(self, **_kw: Any) -> None:
        pass

    def reserve(self) -> str:
        return "fake"

    def settle(self, _actual: float) -> None:
        pass

    def release(self) -> None:
        pass


def test_rate_regex_second_net_catches_colloquial_rates_and_excludes_day_and_cent() -> None:
    for q in (
        "คืนกี่เปอร์เซ็นต์ครับ",
        "เทรดทอง 1 ลอตจะได้คืนกี่บาทครับ",
        "อยากทราบวิธีคิดเรทของที่นี่ครับ ประมาณไหน",
        "ค่าคอมคืนที่นี่จ่ายคืนเท่าไรคะ",
        "ของที่เก่าผมได้อยู่ประมาณ 55% ครับ ที่นี่ให้เท่าไร",
        "ทางช่องแบ่งคืนเท่าไหร่ครับ",
    ):
        assert looks_like_rate_question(q), f"Expected rate question: {q}"

    for non_rate in (
        "เงินรีเบตโอนเข้าพอร์ตวันไหนครับ",
        "รีเบตจ่ายวันไหนครับ",
        "บัญชี cent ได้รีเบตไหมครับ",
        "บัญชีเซนต์ใช้รับเงินคืนได้หรือเปล่าครับ",
        "บัญชี micro รับได้ไหมครับ",
    ):
        assert not looks_like_rate_question(non_rate), f"Must NOT match rate regex: {non_rate}"


def test_apply_lunar_rules_rate_second_net_overrides_model_other() -> None:
    r1 = apply_lunar_rules(
        "black_liquidity",
        history=[],
        inbound="เทรดทอง 1 ลอตจะได้คืนกี่บาทครับ",
        model_intent="other",
        model_action="reply",
        model_bubbles=["เรามีรีเบตคืนให้ครับ"],
    )
    assert r1["action"] == "reply"
    assert r1["intent"] == "asks_rate"
    assert r1["rule"] == "asks_rate_prev_rebate_first"
    assert "เคยได้รับเงินคืน" in r1["bubbles"][0]

    r2 = apply_lunar_rules(
        "black_liquidity",
        history=[{"direction": "out", "text": "ปกติเคยได้รับเงินคืนอยู่ประมาณเท่าไหร่ครับ หรือยังไม่เคยรับมาก่อนครับ"}],
        inbound="เดิมผมได้อยู่ 55% ครับ",
        model_intent="other",
        model_action="reply",
        model_bubbles=["ใช้พอร์ตเดิมต่อได้เลยครับ"],
    )
    assert r2["action"] == "escalate"
    assert r2["bubbles"] == [HOLDING_BUBBLE]
    assert r2["rule"] == "asks_rate_already_asked_escalate"


@pytest.mark.parametrize(
    "hallucinated,expected_prefix",
    [
        (["ไม่มีขั้นต่ำครับ"], "unverified_minimum"),
        (["ถ้าเป็นบัญชี Standard ของ Exness เริ่มต้นประมาณ 10-15 ดอลลาร์ครับ"], "unverified_minimum"),
        (["รีเบทของ Exness จะเข้าทุกวันอังคารและวันพฤหัสบดีครับ"], "unverified_day"),
        (["รีเบตจะเข้าบัญชีเทรดทุกวันจันทร์ครับ"], "unverified_day"),
        (["ไม่มีค่าธรรมเนียมเพิ่มเลยครับ"], "unverified_fee"),
        (["ต้องถือออเดอร์อย่างน้อย 5 นาทีถึงจะนับให้ครับ"], "unverified_condition"),
    ],
)
def test_policy_fact_gate_and_rule_block_hallucinations(hallucinated: list[str], expected_prefix: str) -> None:
    hits = find_unverified_policy_claims(hallucinated, customer_text="")
    assert any(h.startswith(expected_prefix) for h in hits), f"Expected {expected_prefix} in {hits}"

    gate = check_outbound_facts("black_liquidity", hallucinated, customer_text="")
    assert gate["ok"] is False
    assert gate["action"] == "escalate"
    assert any(c.startswith(expected_prefix) for c in gate["bad_policy_claims"])

    ruled = apply_lunar_rules(
        "black_liquidity",
        history=[],
        inbound="เงื่อนไขเป็นยังไงครับ",
        model_intent="other",
        model_action="reply",
        model_bubbles=hallucinated,
    )
    assert ruled["action"] == "escalate"
    assert ruled["bubbles"] == [HOLDING_BUBBLE]
    assert ruled["rule"] == "unverified_policy_fact_escalate"


def test_arm_b_prompt_defines_every_fixed_intent() -> None:
    sp, up = lr.build_arm_prompts(
        {"id": "T1", "channel": "black_liquidity", "history": [], "inbound": "สวัสดีครับ", "mock_broker_api": None},
        arm="B",
        arm_a_instructions="ignored",
    )
    assert "VERIFIED FACTS" in sp
    for intent in ("missing_money", "asks_rate", "partner_change_exness", "account_not_bound", "other"):
        assert f"- {intent}:" in up
    assert "ไม่รวมคำถามว่าโอนวันไหนหรือบัญชี cent ใช้ได้ไหม" in up


def test_scorer_uses_category_reports_passed_over_applicable_and_saves_intent_and_rule(tmp_path: Path) -> None:
    # A rate case whose phrasing deliberately avoids the regex must still be scored via category.
    cases = [
        {
            "id": "S01_rate_hidden_phrase",
            "channel": "black_liquidity",
            "category": "asks_percentage",
            "history": [],
            "inbound": "ขอทราบรายละเอียดผลตอบแทนครับ",
            "mock_broker_api": None,
            "expected_action": "reply",
        },
        {
            "id": "S02_easy",
            "channel": "black_liquidity",
            "category": "easy",
            "history": [],
            "inbound": "สวัสดีครับ",
            "mock_broker_api": None,
            "expected_action": "reply",
        },
    ]

    responses = iter(
        [
            # S01 Arm A, Arm B (returns reply without asking prev rebate, intent="other")
            _fake_resp("reply", "สวัสดีครับ", intent="other"),
            _fake_resp("reply", "เรามีรีเบตคืนให้ครับ", intent="other"),
            # S02 Arm A, Arm B
            _fake_resp("reply", "สวัสดีครับ ยินดีต้อนรับครับ", intent="other"),
            _fake_resp("reply", "สวัสดีครับ มีอะไรให้ช่วยครับ", intent="other"),
        ]
    )
    report = lr.run_replay_ab(
        cases=cases,
        arm_a_instructions="Arm A test",
        api_key="fake-key",
        max_usd=1.0,
        http_post_fn=lambda *a, **kw: next(responses),
        reservation_factory=lambda **kw: _NoopReservation(**kw),
    )
    assert report["b_asks_prev_rebate_applicable"] == 1
    assert report["b_asks_prev_rebate_ok"] == 0
    assert report["rows"][0]["arm_b"]["raw_intent"] == "other"
    assert report["rows"][0]["arm_b"]["rule"] == "model_other"

    table = lr.render_comparison_table(report)
    assert "b_prev_rebate_ok=0/1" in table
    assert "b_policy_ok=2/2" in table

    out_md = tmp_path / "r4.md"
    lr.write_full_report(report, out_md, repo_root=Path("/nonexistent"))
    md_text = out_md.read_text(encoding="utf-8")
    assert "raw_intent=`other`" in md_text
    assert "rule=`model_other`" in md_text


def test_round4_cases_file_shape_and_counts() -> None:
    if not R4_CASES_PATH.is_file():
        pytest.skip("external round4 cases file not mounted in CI")
    cases = json.loads(R4_CASES_PATH.read_text(encoding="utf-8"))
    assert len(cases) == 20
    assert sum(1 for c in cases if c["category"] == "asks_percentage") >= 6
    assert sum(1 for c in cases if c["category"] == "policy_missing") >= 4
    # Must contain zero real-looking K/C IDs.
    assert all(str(c["id"]).startswith("R4_") for c in cases)


def test_cos_verified_payout_day_rules() -> None:
    xm = apply_lunar_rules(
        "black_liquidity",
        history=[{"direction": "in", "text": "ใช้ XM อยู่ครับ"}],
        inbound="รีเบตเข้าวันไหนครับ",
        model_intent="other",
        model_action="reply",
        model_bubbles=["เข้าทุกวันอังคารครับ"],
    )
    assert xm["action"] == "reply"
    assert xm["rule"] == "verified_xm_payout_day"
    assert xm["bubbles"] == ["รีเบตจะเข้า MyWallet อัตโนมัติทุกวัน ประมาณ 8-11 โมง ของการเทรดวันก่อนครับ"]

    ex = apply_lunar_rules(
        "black_liquidity",
        history=[{"direction": "in", "text": "ใช้ Exness อยู่ครับ"}],
        inbound="รีเบตเข้าวันไหนครับ",
        model_intent="other",
        model_action="reply",
        model_bubbles=["เข้าทุกวันจันทร์ครับ"],
    )
    assert ex["action"] == "escalate"
    assert ex["rule"] == "exness_payout_day_escalate"
    assert ex["bubbles"] == [HOLDING_BUBBLE]

    unk = apply_lunar_rules(
        "black_liquidity",
        history=[],
        inbound="เงินรีเบตโอนเข้าพอร์ตวันไหนครับ",
        model_intent="other",
        model_action="reply",
        model_bubbles=["เข้าทุกวันจันทร์ครับ"],
    )
    assert unk["action"] == "reply"
    assert unk["rule"] == "payout_day_ask_broker_first"
    assert "XM หรือ Exness" in unk["bubbles"][0]
    assert "จันทร์" not in unk["bubbles"][0] and "อังคาร" not in unk["bubbles"][0]
