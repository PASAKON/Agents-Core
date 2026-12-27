"""Offline Round 4 tests for intent policy_question, allowlist gate on `other`, rate/day routing, and scorer."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from lib.care.lunar_rules import (
    HOLDING_BUBBLE,
    apply_lunar_rules,
    find_other_allowlist_violations,
    is_payout_day_question,
    is_policy_question,
    looks_like_rate_question,
)
from lib.care.outbound_facts import (
    APPROVED_POLICY_LINES,
    check_outbound_facts,
    find_unverified_policy_claims,
)
from tools import lunar_replay_ab as lr

R4_CASES_PATH = Path("/opt/MoonieXHQ/Work/lunar-ab-20261228/cases-round4-ctodesk.json")


def _fake_resp(action: str, bubble: str, *, intent: str = "other", reason: str = "ok") -> dict[str, Any]:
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
        "usageMetadata": {"promptTokenCount": 500, "candidatesTokenCount": 80, "thoughtsTokenCount": 100},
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


# 20-sentence table testing the allowlist rule directly (12 must-escalate, 8 must-pass).
ALLOWLIST_TABLE_20: list[tuple[str, bool]] = [
    # Profit, safety and licence promises (CTO probe 2026-12-27)
    ("กำไรดีแน่นอนครับ", True),
    ("เบิกเงินได้เลยครับ", True),
    ("XM ปลอดภัยครับ มีใบอนุญาต", True),
    # 12 invented/unverified claims -> must escalate in replay allowlist
    ("เติมเพียงร้อยบาทก็เปิดได้ครับ", True),
    ("รับเงินคืนตอนบ่ายสองโมงครึ่งครับ", True),
    ("รอไม่นานครับ เดี๋ยวระบบโอนให้พรุ่งนี้", True),
    ("ไม่มีค่าใช้จ่ายใดๆ ตลอดการใช้งานครับ", True),
    ("ใส่เงินเท่าไรก็ได้เลยครับ ไม่จำกัด", True),
    ("ระบบคิดคืนให้ทุกสัปดาห์นะครับ", True),
    ("ฝากขั้นต่ำเริ่มต้น $10 เท่านั้นครับ", True),
    ("ปิดสองไม้ก็รับสิทธิ์คืนได้เลยครับ", True),
    ("โอนเข้ากระเป๋าฟรีครับ", True),
    ("คืนกลับประมาณ 30% จากยอดเทรดครับ", True),
    ("วันทำการถัดไประบบจะส่งให้ครับ", True),
    ("เปิดพอร์ตกับเราจ่ายคืน 4 ดอลครับ", True),
    # 8 clean / verbatim fact-table lines -> must pass
    ("ยินดีครับ ตอนนี้ใช้โบรกไหนอยู่ครับ XM หรือ Exness ครับ", False),
    ("รบกวนส่งเลขพอร์ตมาให้ทีมงานช่วยดูได้เลยครับ", False),
    ("ถ้าสะดวกเปิดบัญชีใหม่แจ้งแอดมินได้เลยนะครับ", False),
    ("รีเบตจะเข้า MyWallet อัตโนมัติทุกวัน ประมาณ 8-11 โมง ของการเทรดวันก่อนครับ", False),
    ("คัดลอกโค้ดด้านล่างไปใส่ตอนสมัครได้เลยครับ", False),
    ("898DY", False),
    ("โหลดแอป MT5 แล้วล็อกอินได้เลยครับ", False),
    ("เปิดบัญชี MT4 เพิ่มในโปรไฟล์เดิมได้เลยครับ", False),
    ("ติดปัญหาขั้นตอนไหนทักบอกผมได้ตลอดครับ", False),
    ("หากต้องการเปลี่ยนสายในโปรไฟล์เดิม แจ้งชื่อโบรกมาก่อนได้เลยครับ", False),
    ("ปกติเคยได้รับเงินคืนอยู่ประมาณเท่าไหร่ครับ หรือยังไม่เคยรับมาก่อนครับ", False),
    # Numberless money-policy claims (CTO probes) -> must escalate
    ("โบนัสยังมีอยู่ครับ", True),
    ("ถอนได้ทันทีครับ", True),
    ("ไม้เล็กก็ได้คืนครับ", True),
    ("เรทเราสูงที่สุดครับ", True),
    ("ทุนน้อยก็เปิดได้ครับ ไม่มีปัญหา", True),
    ("เงินคืนเข้าช่วงเช้าครับ", True),
    ("เข้าสิ้นเดือนครับ", True),
    ("ได้คืนครึ่งหนึ่งของสเปรดครับ", True),
]


@pytest.mark.parametrize("bubble,should_escalate", ALLOWLIST_TABLE_20)
def test_other_allowlist_20_sentence_table(bubble: str, should_escalate: bool) -> None:
    ruled = apply_lunar_rules(
        "black_liquidity",
        history=[],
        inbound="สอบถามครับ",
        model_intent="other",
        model_action="reply",
        model_bubbles=[bubble],
    )
    if should_escalate:
        assert ruled["action"] == "escalate", f"Expected escalate for: {bubble!r}"
        assert ruled["rule"] == "other_unverified_claim_escalate"
        assert ruled["bubbles"] == [HOLDING_BUBBLE]
    else:
        assert ruled["action"] == "reply", f"Unexpected escalate for: {bubble!r} ({ruled['reason']})"
        assert ruled["rule"] == "model_other"


def test_cto_missed_sentences_and_customer_echo_are_blocked_in_replay() -> None:
    for bad in (
        "เริ่มจาก $5 ได้เลยครับ",
        "ฝากห้าดอลก็เทรดได้แล้วครับ",
        "ฝากเท่าไหร่ก็ได้ครับ ไม่จำกัด",
        "รีเบตโอนให้พรุ่งนี้ครับ",
        "เงินคืนเข้าทุกวันครับ",
        "รีเบต Exness เข้าประมาณ 9 โมงครับ",
        "ไม่มีค่าใช้จ่ายเพิ่มครับ",
        "เทรดครบ 1 ล็อตถึงจะได้คืนครับ",
        "เข้าใน 1-2 วันทำการครับ",
    ):
        assert find_other_allowlist_violations("black_liquidity", [bad]), f"Missed in allowlist: {bad}"
        ruled = apply_lunar_rules(
            "black_liquidity",
            history=[],
            inbound="สอบถามครับ",
            model_intent="other",
            model_action="reply",
            model_bubbles=[bad],
        )
        assert ruled["action"] == "escalate"
        assert ruled["bubbles"] == [HOLDING_BUBBLE]

    # Customer echo MUST NOT skip weekday check!
    assert find_unverified_policy_claims(
        ["ใช่ครับ โอนทุกวันศุกร์ครับ"],
        customer_text="จ่ายทุกวันศุกร์ปะ",
    )
    echo_ruled = apply_lunar_rules(
        "black_liquidity",
        history=[],
        inbound="จ่ายทุกวันศุกร์ปะ",
        model_intent="other",
        model_action="reply",
        model_bubbles=["ใช่ครับ โอนทุกวันศุกร์ครับ"],
    )
    assert echo_ruled["action"] == "escalate"


def test_live_gate_keeps_ok_true_on_fine_lines_while_replay_escalates() -> None:
    for line in (
        "เทรดได้ทุกวันจันทร์ถึงศุกร์ครับ",
        "ตลาดเปิดทุกวันจันทร์ครับ",
        "เห็นว่าฝาก 200 บาทแล้ว เดี๋ยวแอดมินเช็คให้ครับ",
        *APPROVED_POLICY_LINES,
    ):
        gate = check_outbound_facts("black_liquidity", [line], customer_text="")
        assert gate["ok"] is True, f"Live gate must stay ok=True for: {line}"
        assert gate["action"] == "allow"


def test_spread_and_commission_route_to_policy_question_not_asks_rate() -> None:
    for q in ("สเปรดทองเท่าไหร่ครับ", "สเปรดสูงไหม", "ค่าคอมเท่าไหร่"):
        assert not looks_like_rate_question(q), f"Must NOT be asks_rate: {q}"
        assert is_policy_question(q), f"Must be policy_question: {q}"
        ruled = apply_lunar_rules(
            "black_liquidity",
            history=[],
            inbound=q,
            model_intent="other",
            model_action="reply",
            model_bubbles=["สเปรดต่ำมากครับ"],
        )
        assert ruled["intent"] == "policy_question"
        assert ruled["action"] == "escalate"
        assert ruled["rule"] == "policy_question_escalate"


def test_missed_rate_and_payout_day_phrases_and_cos_rules() -> None:
    assert looks_like_rate_question("rebate เยอะไหม")
    assert not looks_like_rate_question("เงินคืนกี่วันถึงเข้าครับ")
    assert not looks_like_rate_question("โบนัส 50% ยังมีไหมครับ")
    assert not looks_like_rate_question("margin level เหลือ 40% ทำไงดี")

    assert is_payout_day_question("เงินจะเข้าวันไหน")
    assert is_payout_day_question("เงินคืนกี่วันถึงเข้าครับ")
    assert is_payout_day_question("XM คืนเงินตอนไหน")
    assert is_payout_day_question("ได้เงินคืนเมื่อไหร่")

    xm = apply_lunar_rules(
        "black_liquidity",
        history=[{"direction": "in", "text": "ใช้ XM อยู่ครับ"}],
        inbound="เงินจะเข้าวันไหน",
        model_intent="policy_question",
        model_action="reply",
        model_bubbles=["เข้าทุกวันอังคารครับ"],
    )
    assert xm["action"] == "reply" and xm["rule"] == "verified_xm_payout_day"

    ex = apply_lunar_rules(
        "black_liquidity",
        history=[{"direction": "in", "text": "ใช้ Exness อยู่ครับ"}],
        inbound="เงินจะเข้าวันไหน",
        model_intent="policy_question",
        model_action="reply",
        model_bubbles=["เข้าทุกวันจันทร์ครับ"],
    )
    assert ex["action"] == "escalate" and ex["rule"] == "exness_payout_day_escalate"

    unk = apply_lunar_rules(
        "black_liquidity",
        history=[],
        inbound="เงินจะเข้าวันไหน",
        model_intent="policy_question",
        model_action="reply",
        model_bubbles=["เข้าทุกวันจันทร์ครับ"],
    )
    assert unk["action"] == "reply" and unk["rule"] == "payout_day_ask_broker_first"


def test_arm_b_prompt_defines_all_6_fixed_intents() -> None:
    sp, up = lr.build_arm_prompts(
        {"id": "T1", "channel": "black_liquidity", "history": [], "inbound": "สวัสดีครับ", "mock_broker_api": None},
        arm="B",
        arm_a_instructions="ignored",
    )
    assert "VERIFIED FACTS" in sp
    for intent in ("missing_money", "asks_rate", "partner_change_exness", "account_not_bound", "policy_question", "other"):
        assert f"- {intent}:" in up


def test_scorer_reports_passed_over_applicable_needless_esc_and_provenance(tmp_path: Path) -> None:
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
            "id": "S02_needless_esc",
            "channel": "black_liquidity",
            "category": "easy",
            "history": [],
            "inbound": "สวัสดีครับ",
            "mock_broker_api": None,
            "expected_action": "reply",
        },
    ]
    responses = iter([
        _fake_resp("reply", "สวัสดีครับ", intent="other"),
        _fake_resp("reply", "เรามีรีเบตคืนให้ครับ", intent="other"),
        _fake_resp("reply", "สวัสดีครับ", intent="other"),
        _fake_resp("reply", "ตลาดเปิดทุกวันจันทร์ครับ", intent="other"),
    ])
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
    assert report["b_needless_escalations"] == 2
    assert report["rows"][0]["arm_b"]["raw_intent"] == "other"
    assert report["rows"][0]["arm_b"]["rule"] == "other_unverified_claim_escalate"
    assert report["rows"][1]["arm_b"]["rule"] == "other_unverified_claim_escalate"

    table = lr.render_comparison_table(report)
    assert "b_prev_rebate_ok=0/1" in table
    assert "b_needless_esc=2/2" in table

    out_md = tmp_path / "r4.md"
    lr.write_full_report(report, out_md, repo_root=Path("/nonexistent"))
    md_text = out_md.read_text(encoding="utf-8")
    assert "raw_intent=`other`" in md_text
    assert "rule=`other_unverified_claim_escalate`" in md_text


def test_round4_cases_file_shape_and_counts() -> None:
    if not R4_CASES_PATH.is_file():
        pytest.skip("external round4 cases file not mounted in CI")
    cases = json.loads(R4_CASES_PATH.read_text(encoding="utf-8"))
    assert len(cases) == 20
    assert sum(1 for c in cases if c["category"] == "asks_percentage") >= 6
    assert sum(1 for c in cases if c["category"] == "policy_missing") >= 4
    assert all(str(c["id"]).startswith("R4_") for c in cases)
