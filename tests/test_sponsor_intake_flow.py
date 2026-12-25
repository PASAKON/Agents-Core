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


@pytest.mark.parametrize("channel", ["dm", "line"])
@pytest.mark.parametrize(
    "text",
    [
        "เอเจนซี่สนใจจ้างรีวิวคลิปครับ",
        "agency สนใจสปอนเซอร์ครับ",
        "บริษัทสนใจร่วมงานครับ",
        "โบรคเกอร์สนใจลงโฆษณาครับ",
        "บริษัท จำกัด สนใจร่วมงานครับ",
    ],
)
def test_bare_company_words_do_not_count_as_company_name(channel: str, text: str) -> None:
    msgs = [{"direction": "in", "text": text}]
    d = plan_lunar_turn(msgs) if channel == "dm" else plan_bl_line_oa_turn(msgs)
    assert d.action == "reply" and d.stage == "sponsor_intake_ask"
    lines = _dm_lines(d) if channel == "dm" else list(d.bubbles)
    assert SPONSOR_ASK_COMPANY in lines


@pytest.mark.parametrize("channel", ["dm", "line"])
def test_explicit_human_request_with_sponsor_escalates_immediately(channel: str) -> None:
    msgs = [{"direction": "in", "text": "ขอคุยกับแอดมินเรื่องสปอนเซอร์ครับ"}]
    if channel == "dm":
        d = plan_lunar_turn(msgs)
        assert d.action == "needs_human" and d.stage == "escalate_human"
        assert not d.bubbles
    else:
        d = plan_bl_line_oa_turn(msgs)
        assert d.action == "needs_human" and d.stage == "escalate_coo_human_requested"
        assert not d.bubbles


@pytest.mark.parametrize("channel", ["dm", "line"])
@pytest.mark.parametrize("later", ["ขอบคุณครับ", "สนใจรับรีเบต Exness ครับ"])
def test_room_is_not_sticky_after_handoff_sent(channel: str, later: str) -> None:
    msgs = [
        {"direction": "in", "text": "มาจากบริษัท FakeCo สนใจจ้างรีวิวคลิป TikTok ครับ"},
        {"direction": "out", "text": SPONSOR_HANDOFF_BUBBLES[0]},
        {"direction": "out", "text": SPONSOR_HANDOFF_BUBBLES[1]},
        {"direction": "in", "text": later},
    ]
    d = plan_lunar_turn(msgs) if channel == "dm" else plan_bl_line_oa_turn(msgs)
    assert d.stage not in ("sponsor_intake_ask", "escalate_sponsor_handoff")


@pytest.mark.parametrize("delivered", [True, False])
def test_dm_cli_sponsor_handoff_alerts_before_send_and_skips_when_undelivered(
    tmp_path, monkeypatch: pytest.MonkeyPatch, delivered: bool
) -> None:
    from tools.bl_dm import cli as dm_cli
    from tools.bl_dm.browser import DmMessage, ThreadState
    from tools.bl_dm.ledger import DMLedger

    events: list[str] = []
    sent_batches: list[list[str]] = []

    class _FakeDmBrowser:
        dry_run = False

        def reply_conversation(self, cid: str, parts: list[str], folder: str = "inbox"):
            events.append("send")
            sent_batches.append(list(parts))
            return {"status": "sent"}

        def capture_chat_pane_screenshot(self, dest, conv_id="", folder="inbox"):
            return ""

    def _fake_notify(alert_text: str) -> dict:
        events.append("alert")
        assert "FakeCo" in alert_text
        return {"delivered": delivered, "recipient": "coo", "detail": "ok" if delivered else "fail"}

    monkeypatch.setattr(dm_cli, "export_dm_case_file", lambda **_kw: str(tmp_path / "case.json"))

    state = ThreadState(
        handle="fake_sponsor_dm",
        display_name="Fake Sponsor",
        conv_id="conv-fake-1",
        folder="inbox",
        exists=True,
        messages=[
            DmMessage(
                direction="in",
                text="มาจากบริษัท FakeCo สนใจจ้างรีวิวคลิป TikTok ครับ",
                kind="text",
            )
        ],
    )
    with DMLedger(tmp_path / "dm_state") as ledger:
        res = dm_cli._handle_opened_defense_thread(
            state,
            fallback_handle="fake_sponsor_dm",
            conv_id="conv-fake-1",
            folder="inbox",
            ledger=ledger,
            config={},
            browser=_FakeDmBrowser(),
            live=True,
            engine="lunar",
            private_vars={"line_oa_basic_id": "@484hmkqs"},
            coo_notifier=_fake_notify,
        )
        assert res["action"] == "needs_human", res
        assert res.get("lunar_stage") == "escalate_sponsor_handoff", res
        if delivered:
            assert events == ["alert", "send"]
            assert sent_batches == [list(SPONSOR_HANDOFF_BUBBLES)]
            assert res["coo_escalated"] is True
        else:
            assert events == ["alert"]
            assert sent_batches == []
            assert res["coo_escalated"] is False


@pytest.mark.parametrize("delivered", [True, False])
def test_line_oa_cli_sponsor_handoff_alerts_before_send_and_skips_when_undelivered(
    tmp_path, delivered: bool
) -> None:
    from tools.bl_line_oa import cli as oa_cli
    from tools.bl_line_oa.browser import LineOaMessage, LineOaThreadState
    from tools.bl_line_oa.ledger import BlLineOaLedger

    events: list[str] = []
    sent_batches: list[list[str]] = []

    class _FakeOaBrowser:
        dry_run = False

        def send_bubbles(self, display_name: str, bubbles: list[str]):
            events.append("send")
            sent_batches.append(list(bubbles))
            return {"status": "sent", "sent_count": len(bubbles)}

    def _fake_notify(alert_text: str) -> dict:
        events.append("alert")
        assert "FakeCo" in alert_text
        return {"delivered": delivered, "recipient": "coo", "detail": "ok" if delivered else "fail"}

    state = LineOaThreadState(
        display_name="Fake Sponsor OA",
        chat_id="U1234567890abcdef1234567890abcdef",
        exists=True,
        messages=[
            LineOaMessage(
                direction="in",
                text="มาจากบริษัท FakeCo สนใจจ้างรีวิวคลิป TikTok ครับ",
                kind="text",
                msg_id="m-sp-1",
            )
        ],
    )
    with BlLineOaLedger(tmp_path / "oa_state") as ledger:
        res = oa_cli.process_opened_thread(
            state,
            sidebar_preview="มาจากบริษัท FakeCo",
            ledger=ledger,
            browser=_FakeOaBrowser(),
            private_vars={},
            live=True,
            coo_notifier=_fake_notify,
        )
        assert res["action"] == "needs_human", res
        assert res.get("stage") == "escalate_sponsor_handoff", res
        if delivered:
            assert events == ["alert", "send"]
            assert sent_batches == [list(SPONSOR_HANDOFF_BUBBLES)]
            assert res["handoff_sent"] is True
            assert res["coo_escalated"] is True
        else:
            assert events == ["alert"]
            assert sent_batches == []
            assert res["handoff_sent"] is False
            assert res["coo_escalated"] is False


@pytest.mark.parametrize("channel", ["dm", "line"])
@pytest.mark.parametrize(
    "text",
    [
        "สวัสดีครับ จากบริษัทบลูฟิน อยากจ้างรีวิวคลิปสั้น",  # no space after the keyword
        "ติดต่องานครับ ผมจาก Bluefin อยากให้รีวิวแอป",  # no keyword, Latin name
    ],
)
def test_company_name_without_a_space_is_not_asked_again(channel: str, text: str) -> None:
    msgs = [{"direction": "in", "text": text}]
    d = plan_lunar_turn(msgs) if channel == "dm" else plan_bl_line_oa_turn(msgs)
    assert d.stage == "escalate_sponsor_handoff"


@pytest.mark.parametrize("text", ["เห็นช่องจาก tiktok อยากจ้างรีวิวคลิป", "เราเป็นบริษัทเล็กๆ จ้างรีวิวคลิป"])
def test_words_after_the_keyword_that_are_not_a_name(text: str) -> None:
    assert plan_lunar_turn([{"direction": "in", "text": text}]).stage == "sponsor_intake_ask"
