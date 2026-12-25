"""Offline tests for sponsor/agency intake flow (CEO Q-20261225-0505-f48d) in bl_dm & bl_line_oa.

Fake data only. Zero network calls.
"""
from __future__ import annotations

import pytest

from tools.bl_dm.lunar import (
    SPONSOR_ASK_COMPANY,
    SPONSOR_ASK_REVIEW_TYPE,
    SPONSOR_HANDOFF_BUBBLES,
    plan_lunar_turn,
)
from tools.bl_line_oa.engine import plan_bl_line_oa_turn


def _dm_lines(decision) -> list[str]:
    return [ln for ln in (decision.reply_text or "").splitlines() if ln.strip()]


@pytest.mark.parametrize("channel", ["dm", "line"])
def test_sponsor_missing_both_asks_both_once(channel: str) -> None:
    msgs = [{"direction": "in", "text": "สนใจร่วมงานสปอนเซอร์ครับ"}]
    if channel == "dm":
        d = plan_lunar_turn(msgs)
        assert d.action == "reply" and d.stage == "sponsor_intake_ask"
        assert _dm_lines(d) == [SPONSOR_ASK_COMPANY, SPONSOR_ASK_REVIEW_TYPE]
    else:
        d = plan_bl_line_oa_turn(msgs)
        assert d.action == "reply" and d.stage == "sponsor_intake_ask"
        assert d.bubbles == (SPONSOR_ASK_COMPANY, SPONSOR_ASK_REVIEW_TYPE)


@pytest.mark.parametrize("channel", ["dm", "line"])
def test_sponsor_missing_only_company(channel: str) -> None:
    msgs = [{"direction": "in", "text": "สนใจสปอนเซอร์รีวิวคลิปสั้น TikTok ครับ"}]
    if channel == "dm":
        d = plan_lunar_turn(msgs)
        assert d.action == "reply" and d.stage == "sponsor_intake_ask"
        assert _dm_lines(d) == [SPONSOR_ASK_COMPANY]
    else:
        d = plan_bl_line_oa_turn(msgs)
        assert d.action == "reply" and d.stage == "sponsor_intake_ask"
        assert d.bubbles == (SPONSOR_ASK_COMPANY,)


@pytest.mark.parametrize("channel", ["dm", "line"])
def test_sponsor_missing_only_review_type(channel: str) -> None:
    msgs = [{"direction": "in", "text": "มาจากบริษัท FakeAgency สนใจสปอนเซอร์ครับ"}]
    if channel == "dm":
        d = plan_lunar_turn(msgs)
        assert d.action == "reply" and d.stage == "sponsor_intake_ask"
        assert _dm_lines(d) == [SPONSOR_ASK_REVIEW_TYPE]
    else:
        d = plan_bl_line_oa_turn(msgs)
        assert d.action == "reply" and d.stage == "sponsor_intake_ask"
        assert d.bubbles == (SPONSOR_ASK_REVIEW_TYPE,)


@pytest.mark.parametrize("channel", ["dm", "line"])
def test_sponsor_both_given_hands_over_to_coo_without_asking(channel: str) -> None:
    msgs = [{"direction": "in", "text": "มาจากบริษัท FakeCo สนใจจ้างรีวิวคลิป TikTok ครับ"}]
    if channel == "dm":
        d = plan_lunar_turn(msgs)
        assert d.action == "needs_human" and d.stage == "escalate_sponsor_handoff"
        assert tuple(_dm_lines(d)) == SPONSOR_HANDOFF_BUBBLES
        assert d.reason.startswith("sponsor_handoff:company=True,review=True|")
    else:
        d = plan_bl_line_oa_turn(msgs)
        assert d.action == "needs_human" and d.stage == "escalate_sponsor_handoff"
        assert d.bubbles == SPONSOR_HANDOFF_BUBBLES
        assert d.reason.startswith("sponsor_handoff:company=True,review=True|")


@pytest.mark.parametrize("channel", ["dm", "line"])
def test_sponsor_never_asks_twice(channel: str) -> None:
    msgs = [
        {"direction": "in", "text": "สนใจร่วมงานครับ"},
        {"direction": "out", "text": SPONSOR_ASK_COMPANY},
        {"direction": "out", "text": SPONSOR_ASK_REVIEW_TYPE},
        {"direction": "in", "text": "ขอคุยรายละเอียดครับ"},
    ]
    if channel == "dm":
        d = plan_lunar_turn(msgs)
        assert d.action == "needs_human" and d.stage == "escalate_sponsor_handoff"
        assert tuple(_dm_lines(d)) == SPONSOR_HANDOFF_BUBBLES
    else:
        d = plan_bl_line_oa_turn(msgs)
        assert d.action == "needs_human" and d.stage == "escalate_sponsor_handoff"
        assert d.bubbles == SPONSOR_HANDOFF_BUBBLES


@pytest.mark.parametrize("channel", ["dm", "line"])
def test_human_request_escalates_immediately_without_sponsor_questions(channel: str) -> None:
    msgs = [{"direction": "in", "text": "ขอคุยกับแอดมินคนจริงหน่อยครับ"}]
    if channel == "dm":
        d = plan_lunar_turn(msgs)
        assert d.action == "needs_human" and d.stage == "escalate_human"
        assert not d.reply_text
    else:
        d = plan_bl_line_oa_turn(msgs)
        assert d.action == "needs_human" and d.stage == "escalate_coo_human_requested"
        assert not d.bubbles


@pytest.mark.parametrize("channel", ["dm", "line"])
def test_rebate_customer_mentioning_review_does_not_enter_sponsor_flow(channel: str) -> None:
    msgs = [{"direction": "in", "text": "ดูคลิปรีวิวมาครับ สนใจขอรับรีเบต Exness"}]
    if channel == "dm":
        d = plan_lunar_turn(msgs)
        assert d.stage not in ("sponsor_intake_ask", "escalate_sponsor_handoff")
    else:
        d = plan_bl_line_oa_turn(msgs)
        assert d.stage not in ("sponsor_intake_ask", "escalate_sponsor_handoff")
