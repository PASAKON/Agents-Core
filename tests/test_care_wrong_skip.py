"""The model may not choose silence when the customer has just answered our question."""
import time

import pytest

from tools import care_runner as cr

ASK_BROKER = "สวัสดีครับ ตอนนี้เทรดใช้โบรกไหนอยู่ครับ XM หรือ Exness ครับ"


def _in(t):
    return {"direction": "in", "text": t}


def _out(t):
    return {"direction": "out", "text": t}


def _turn(monkeypatch, tmp_path, msgs, action="skip"):
    monkeypatch.setattr(cr, "_resolve_lunar_agno_url", lambda env: "http://127.0.0.1:1")
    monkeypatch.setattr(
        cr, "_call_lunar_agno_care_turn", lambda **kw: {"action": action, "confidence": 0.9, "bubbles": [], "reason": "m"}
    )
    return cr.invoke_care_llm_turn(
        customer_id="U1",
        display_name="N",
        history_data={},
        events_data=[{"type": "text", "text": msgs[-1]["text"], "oa_messages": msgs}],
        media_dir=tmp_path,
        media_files=[],
        account_slug="black_liquidity",
        env={},
    )


ANSWERED = [_in("ตั้งค่ารับเงินคืนรีเบต"), _out(ASK_BROKER), _in("Exness")]


def test_an_answer_to_our_question_gets_the_planned_reply(monkeypatch, tmp_path):
    dec = _turn(monkeypatch, tmp_path, ANSWERED)
    assert dec["action"] == "reply" and dec["bubbles"]
    assert dec["reason"].startswith("wrong_skip:")


def test_an_escalation_is_left_alone(monkeypatch, tmp_path):
    assert _turn(monkeypatch, tmp_path, ANSWERED, action="escalate")["action"] == "escalate"


@pytest.mark.parametrize("last", ["ได้ครับ เดี๋ยวทำ", "👍", "Exness"])
def test_silence_stands_when_we_asked_nothing(monkeypatch, tmp_path, last):
    msgs = ANSWERED[:-1] + [_in("Exness"), _out("ส่งขั้นตอนให้แล้วครับ ทำเสร็จแจ้งได้เลยครับ"), _in(last)]
    assert _turn(monkeypatch, tmp_path, msgs)["action"] == "skip"


@pytest.mark.parametrize("last", ["ครับ", "ครับผม", "โอเคครับ", "ขอบคุณมากครับ", "👍", "ok"])
def test_a_bare_ack_is_not_an_answer(last):
    assert not cr._customer_answered_our_question([_out(ASK_BROKER), _in(last)], ["x"])


def test_a_reply_we_already_sent_is_not_sent_twice():
    msgs = [_out("ทักทายครับ"), _in("x"), _out(ASK_BROKER), _in("Exness")]
    assert cr._customer_answered_our_question(msgs, ["ใหม่"])
    assert not cr._customer_answered_our_question(msgs, ["ใหม่", "ทักทายครับ"])


def test_a_long_message_does_not_hang_the_check():
    t = time.monotonic()
    cr._customer_answered_our_question([_out(ASK_BROKER), _in("ครับ " * 3000 + "x")], ["y"])
    assert time.monotonic() - t < 2
